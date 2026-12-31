//! Portal-backed H.264 packets for the editor and output-local CLI targets.
//! Keep only the newest raw frame while paused. The encoder sees exclusively
//! the selected pixels and never needs to renegotiate when the grip moves.
use super::{Host, portal};
use anyhow::{Context, Result, bail, ensure};
use gst::prelude::*;
use gst_app::{AppSink, AppSrc};
use gst_video::{VideoFrameExt, VideoFrameRef, VideoInfo};
use platform::capture::OutputInfo;
use platform::record::{
    EncodedPacket, PhysicalRect, RecordRegion, VideoCodec, VideoConfig, map_region_to_physical,
};
use record::{
    CropUpdate, PacketSource,
    gpu::{CropDecision, CropTracker},
};
use std::os::fd::AsRawFd;
use std::time::{Duration, Instant};

const FRAME_TIMEOUT: Duration = Duration::from_secs(3);
const POLL: Duration = Duration::from_millis(50);

struct Pipeline {
    pipeline: gst::Pipeline,
    sink: AppSink,
    bus: gst::Bus,
}

impl Pipeline {
    fn new(graph: &str) -> Result<Self> {
        let pipeline = gst::parse::launch(graph)?
            .downcast::<gst::Pipeline>()
            .map_err(|_| anyhow::anyhow!("expected a pipeline"))?;
        let sink = pipeline
            .by_name("out")
            .and_then(|out| out.downcast::<AppSink>().ok())
            .context("missing GStreamer output")?;
        let bus = pipeline.bus().context("missing GStreamer bus")?;
        Ok(Self {
            pipeline,
            sink,
            bus,
        })
    }

    fn start(&self) -> Result<()> {
        if let Err(error) = self.pipeline.set_state(gst::State::Playing) {
            self.check_bus()?;
            return Err(error.into());
        }
        Ok(())
    }

    fn pull(&self, timeout: Duration) -> Result<Option<gst::Sample>> {
        let sample = self
            .sink
            .try_pull_sample(gst::ClockTime::try_from(timeout)?);
        self.check_bus()?;
        ensure!(
            sample.is_some() || !self.sink.is_eos(),
            "video stream ended"
        );
        Ok(sample)
    }

    fn check_bus(&self) -> Result<()> {
        if let Some(msg) = self.bus.pop_filtered(&[gst::MessageType::Error])
            && let gst::MessageView::Error(err) = msg.view()
        {
            bail!("GStreamer: {} ({:?})", err.error(), err.debug());
        }
        Ok(())
    }

    fn first(&self, stop: &dyn Fn() -> bool) -> Result<gst::Sample> {
        let start = Instant::now();
        while !stop() && start.elapsed() < FRAME_TIMEOUT {
            if let Some(sample) = self.pull(POLL)? {
                return Ok(sample);
            }
        }
        bail!("timed out waiting for the first video frame")
    }
}

impl Drop for Pipeline {
    fn drop(&mut self) {
        let _ = self.pipeline.set_state(gst::State::Null);
    }
}

fn video_info(sample: &gst::Sample) -> Result<VideoInfo> {
    let info = VideoInfo::from_caps(sample.caps().context("no video caps")?)?;
    ensure!(
        info.format() == gst_video::VideoFormat::Bgrx,
        "expected BGRx video"
    );
    Ok(info)
}

/// Respect GstVideoMeta row padding, including on odd-sized source monitors.
fn crop_frame(sample: &gst::Sample, size: (u32, u32), crop: PhysicalRect) -> Result<gst::Buffer> {
    let info = video_info(sample)?;
    ensure!(
        (info.width(), info.height()) == size,
        "recording display changed size"
    );
    let buffer = sample.buffer().context("empty PipeWire frame")?;
    let frame = VideoFrameRef::from_buffer_ref_readable(buffer, &info)?;
    let stride = usize::try_from(frame.plane_stride()[0])?;
    let pixels = frame.plane_data(0)?;
    let row_len = crop.width as usize * 4;
    let left = crop.x as usize * 4;
    ensure!(
        crop.x
            .checked_add(crop.width)
            .is_some_and(|right| right <= size.0)
            && crop
                .y
                .checked_add(crop.height)
                .is_some_and(|bottom| bottom <= size.1)
            && left + row_len <= stride,
        "invalid PipeWire crop"
    );
    let mut data = Vec::with_capacity(row_len * crop.height as usize);
    for y in crop.y..crop.y + crop.height {
        let offset = y as usize * stride + left;
        data.extend_from_slice(
            pixels
                .get(offset..offset + row_len)
                .context("short PipeWire row")?,
        );
    }
    Ok(gst::Buffer::from_mut_slice(data))
}

struct Encoder {
    output: Pipeline,
    input: AppSrc,
    interval: gst::ClockTime,
}

impl Encoder {
    fn new(segment: &str, config: &VideoConfig) -> Result<Self> {
        let output = Pipeline::new(&format!(
            "appsrc name=frames format=time is-live=true ! {segment} ! h264parse config-interval=-1 ! \
            video/x-h264,stream-format=byte-stream,alignment=au ! appsink name=out sync=false enable-last-sample=false"
        ))?;
        let input = output
            .pipeline
            .by_name("frames")
            .and_then(|src| src.downcast::<AppSrc>().ok())
            .context("missing GStreamer encoder input")?;
        let info = VideoInfo::builder(gst_video::VideoFormat::Bgrx, config.width, config.height)
            .fps((config.max_fps as i32, 1))
            .build()?;
        input.set_caps(Some(&info.to_caps()?));
        output.start()?;
        Ok(Self {
            output,
            input,
            interval: gst::ClockTime::SECOND / u64::from(config.max_fps),
        })
    }

    fn force_keyframe(&self) -> Result<()> {
        let event = gst_video::UpstreamForceKeyUnitEvent::builder()
            .all_headers(true)
            .build();
        ensure!(
            self.output
                .sink
                .static_pad("sink")
                .context("missing encoder sink pad")?
                .push_event(event),
            "encoder rejected resume keyframe request"
        );
        Ok(())
    }

    fn submit(&self, mut pixels: gst::Buffer, pts: u64) -> Result<()> {
        let frame = pixels.make_mut();
        frame.set_pts(gst::ClockTime::from_nseconds(pts));
        frame.set_duration(self.interval);
        self.input.push_buffer(pixels)?;
        Ok(())
    }

    fn packet(sample: &gst::Sample, pts_ns: u64) -> Result<EncodedPacket> {
        let buffer = sample.buffer().context("empty H.264 packet")?;
        let data = buffer.map_readable()?.as_slice().to_vec();
        let keyframe = !buffer.flags().contains(gst::BufferFlags::DELTA_UNIT);
        Ok(EncodedPacket {
            data,
            pts_ns,
            keyframe,
        })
    }

    fn start(
        config: &VideoConfig,
        first: gst::Buffer,
        stop: &dyn Fn() -> bool,
    ) -> Result<(Self, EncodedPacket)> {
        for segment in portal::encoder::h264_candidates(config.width, config.height, config.max_fps)
        {
            if stop() {
                break;
            }
            let trial = || -> Result<_> {
                let encoder = Self::new(&segment, config)?;
                encoder.submit(first.clone(), 0)?;
                let sample = encoder.output.first(stop)?;
                let packet = Self::packet(&sample, 0)?;
                let unit = record::h264::parse_access_unit(&packet.data)?;
                ensure!(
                    unit.is_idr && unit.sps.is_some() && unit.pps.is_some(),
                    "missing initial H.264 IDR or headers"
                );
                Ok((encoder, packet))
            };
            match trial() {
                Ok(source) => {
                    eprintln!(
                        "[shotori] PipeWire recording {}x{} at up to {} fps via {segment}",
                        config.width, config.height, config.max_fps
                    );
                    return Ok(source);
                }
                Err(err) => eprintln!("[shotori] {segment} failed: {err:#}"),
            }
        }
        bail!("no working H.264 encoder for this selection (GStreamer NVENC, VA, x264 or OpenH264)")
    }
}

pub(super) struct Source {
    // Drop the GStreamer pipelines before closing the authorized remote.
    capture: Pipeline,
    encoder: Encoder,
    _cast: portal::Cast,
    config: VideoConfig,
    logical: (i32, i32),
    size: (u32, u32),
    crop: PhysicalRect,
    moves: Option<async_channel::Receiver<CropUpdate>>,
    tracker: CropTracker,
    first: Option<EncodedPacket>,
    epoch: Instant,
    next_frame: Instant,
    pending: Option<(u64, Instant)>,
    needs_idr: bool,
    discard_pending: bool,
    last_frame: Instant,
}

pub(super) fn open(
    monitor: &OutputInfo,
    region: RecordRegion,
    cursor: bool,
    fps: u32,
    host: Host,
    stop: &dyn Fn() -> bool,
) -> Result<Option<Box<Source>>> {
    let logical = monitor.logical_size;
    ensure!(
        region.fits(logical.0, logical.1),
        "recording region outside {}",
        monitor.name
    );
    ensure!((1..=240).contains(&fps), "invalid recording rate");
    gst::init()?;
    let Some(cast) = portal::select(cursor, Some(monitor), stop)? else {
        return Ok(None);
    };
    // Copy out of PipeWire's small shared pool before the asynchronous
    // appsink can hold the last available buffer during setup or pause.
    let graph = format!(
        "pipewiresrc name=screen fd={} {} {} use-bufferpool=false keepalive-time=250 ! video/x-raw ! \
         identity drop-buffer-flags=corrupted ! videoconvert ! video/x-raw,format=BGRx ! \
         appsink name=out sync=false drop=true max-buffers=1 enable-last-sample=false",
        cast.remote.as_raw_fd(),
        cast.target(),
        portal::BUFFER_POOL
    );
    let capture = Pipeline::new(&graph)?;
    if let Some(screen) = capture.pipeline.by_name("screen")
        && screen.find_property("on-disconnect").is_some()
    {
        screen.set_property_from_str("on-disconnect", "eos");
    }
    capture
        .pipeline
        .use_clock(Some(&gst::SystemClock::obtain()));
    capture.start()?;
    let sample = capture
        .first(stop)
        .context("opening PipeWire screen stream")?;
    let info = video_info(&sample)?;
    let size = (info.width(), info.height());
    let crop = map_region_to_physical(region, logical, size).context("invalid recording crop")?;
    let config = VideoConfig {
        codec: VideoCodec::H264,
        width: crop.width,
        height: crop.height,
        max_fps: fps,
        sps: Vec::new(),
        pps: Vec::new(),
    };
    let pixels = crop_frame(&sample, size, crop)?;
    drop(sample);
    let (encoder, first) = Encoder::start(&config, pixels, stop)?;
    if stop() {
        return Ok(None);
    }
    let moves = match host {
        Host::Cli => None,
        Host::Editor { moves } => Some(moves),
    };
    let epoch = Instant::now();
    let next_frame = epoch + Duration::from(encoder.interval);
    Ok(Some(Box::new(Source {
        capture,
        encoder,
        _cast: cast,
        config,
        logical,
        size,
        crop,
        moves,
        tracker: CropTracker::default(),
        first: Some(first),
        epoch,
        next_frame,
        pending: None,
        discard_pending: false,
        needs_idr: false,
        last_frame: epoch,
    })))
}

impl Source {
    fn move_to(&mut self, origin: (i32, i32)) {
        self.crop = self.crop.moved(origin, self.logical, self.size);
    }

    fn sample(&mut self, deadline: Instant) -> Result<()> {
        if let Some(moves) = &self.moves
            && let Some(origin) = self.tracker.drain(moves, false)
        {
            self.move_to(origin);
            // Discard any image captured before the outline settled.
            self.capture.pull(Duration::ZERO)?;
        }
        let wait = self.next_frame.saturating_duration_since(Instant::now());
        if !wait.is_zero() {
            std::thread::sleep(wait.min(deadline.saturating_duration_since(Instant::now())));
        }
        if Instant::now() < self.next_frame {
            return Ok(());
        }
        let Some(sample) = self
            .capture
            .pull(deadline.saturating_duration_since(Instant::now()))?
        else {
            ensure!(
                self.last_frame.elapsed() < FRAME_TIMEOUT,
                "PipeWire stopped sending frames"
            );
            return Ok(());
        };
        self.last_frame = Instant::now();
        if let Some(moves) = &self.moves {
            let timestamp = sample
                .buffer()
                .and_then(|b| b.pts())
                .zip(self.capture.pipeline.base_time())
                .map_or(0, |(pts, base)| {
                    pts.nseconds().saturating_add(base.nseconds())
                });
            match self.tracker.resolve(
                moves,
                timestamp,
                deadline.saturating_duration_since(Instant::now()),
            ) {
                CropDecision::Keep => {}
                CropDecision::Sample(origin) => self.move_to(origin),
                CropDecision::Settled(origin) => {
                    self.move_to(origin);
                    return Ok(());
                }
                CropDecision::Drop => return Ok(()),
            }
        }
        let pixels = crop_frame(&sample, self.size, self.crop)?;
        drop(sample);
        let now = Instant::now();
        let pts = now.duration_since(self.epoch).as_nanos() as u64;
        if self.needs_idr {
            self.encoder.force_keyframe()?;
        }
        self.encoder.submit(pixels, pts)?;
        self.pending = Some((pts, now));
        let interval = Duration::from(self.encoder.interval);
        self.next_frame = (self.next_frame + interval).max(now + interval / 2);
        Ok(())
    }

    // One outstanding frame keeps backpressure on the raw (droppable) side.
    // A missing inter frame would make the entire rest of its GOP undecodable.
    fn receive(&mut self, timeout: Duration) -> Result<Option<EncodedPacket>> {
        let Some((pts, submitted)) = self.pending else {
            return Ok(None);
        };
        let Some(sample) = self.encoder.output.pull(timeout)? else {
            ensure!(submitted.elapsed() < FRAME_TIMEOUT, "H.264 encoder stalled");
            return Ok(None);
        };
        self.pending = None;
        if std::mem::take(&mut self.discard_pending) {
            return Ok(None);
        }
        let packet = Encoder::packet(&sample, pts)?;
        if self.needs_idr && !packet.keyframe {
            return Ok(None);
        }
        self.needs_idr = false;
        Ok(Some(packet))
    }
}

impl PacketSource for Source {
    fn config(&self) -> VideoConfig {
        self.config.clone()
    }

    fn request_keyframe(&mut self) {
        self.first = None;
        self.needs_idr = true;
        self.discard_pending = self.pending.is_some();
        if let Some((_, submitted)) = &mut self.pending {
            *submitted = Instant::now();
        }
        self.next_frame = Instant::now();
        self.last_frame = self.next_frame;
        // The session does not poll while paused. Throw away the queued raw
        // image, then require a newly delivered sample for the resume IDR.
        self.capture.sink.try_pull_sample(gst::ClockTime::ZERO);
    }

    fn next_packet(&mut self, timeout: Duration) -> Result<Option<EncodedPacket>> {
        if let Some(packet) = self.first.take() {
            return Ok(Some(packet));
        }
        let deadline = Instant::now() + timeout;
        if self.pending.is_none() {
            self.sample(deadline)?;
        }
        self.receive(deadline.saturating_duration_since(Instant::now()))
    }

    fn drain_packet(&mut self) -> Result<Option<EncodedPacket>> {
        if let Some(packet) = self.first.take() {
            return Ok(Some(packet));
        }
        if self.needs_idr {
            return Ok(None);
        }
        if self.pending.is_some() {
            return self
                .receive(FRAME_TIMEOUT)?
                .context("encoder timed out on stop")
                .map(Some);
        }
        Ok(None)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn crop_honors_video_meta_and_rejects_layout_changes() -> Result<()> {
        gst::init()?;
        let format = gst_video::VideoFormat::Bgrx;
        let info = VideoInfo::builder(format, 4, 2).build()?;
        let mut buffer = gst::Buffer::from_mut_slice((0..48u8).collect::<Vec<_>>());
        gst_video::VideoMeta::add_full(
            buffer.make_mut(),
            gst_video::VideoFrameFlags::empty(),
            format,
            4,
            2,
            &[0],
            &[24],
        )?;
        let sample = gst::Sample::builder()
            .buffer(&buffer)
            .caps(&info.to_caps()?)
            .build();
        let crop = PhysicalRect {
            x: 1,
            y: 0,
            width: 2,
            height: 2,
        };
        let clipped = crop_frame(&sample, (4, 2), crop)?;
        let expected = (4..12u8).chain(28..36).collect::<Vec<_>>();
        assert_eq!(clipped.map_readable()?.as_slice(), expected);
        assert!(crop_frame(&sample, (5, 2), crop).is_err());
        assert!(crop_frame(&sample, (4, 2), PhysicalRect { x: 3, ..crop }).is_err());
        Ok(())
    }

    #[test]
    #[ignore = "requires GStreamer with a low-latency H.264 encoder and h264parse"]
    fn first_and_resumed_packets_contain_independent_idrs() -> Result<()> {
        gst::init()?;
        let config = VideoConfig {
            codec: VideoCodec::H264,
            width: 320,
            height: 200,
            max_fps: 30,
            sps: Vec::new(),
            pps: Vec::new(),
        };
        let pixels = || gst::Buffer::from_mut_slice(vec![0u8; 320 * 200 * 4]);
        let (encoder, first) = Encoder::start(&config, pixels(), &|| false)?;
        assert!(first.keyframe);
        encoder.submit(pixels(), 33_333_333)?;
        encoder.output.first(&|| false)?;
        encoder.force_keyframe()?;
        encoder.submit(pixels(), 1_066_666_666)?;
        let resumed = Encoder::packet(&encoder.output.first(&|| false)?, 1_066_666_666)?;
        let unit = record::h264::parse_access_unit(&resumed.data)?;
        assert!(resumed.keyframe && unit.is_idr && unit.sps.is_some() && unit.pps.is_some());
        Ok(())
    }
}
