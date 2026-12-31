//! Probe out of process so a stalled driver can be killed and reaped.
use super::Codec;
use std::{
    io,
    process::{Command, Stdio},
    thread,
    time::{Duration, Instant},
};

pub(super) struct Encoder {
    pub(super) element: String,
    format: &'static str,
    va: bool,
}

impl Encoder {
    fn system(format: &'static str, element: String) -> Self {
        Self {
            element,
            format,
            va: false,
        }
    }

    fn va(format: &'static str, element: String) -> Self {
        Self {
            element,
            format,
            va: true,
        }
    }

    fn system_conversion(&self, color: &str) -> String {
        format!("videoconvert ! video/x-raw,format={}{color}", self.format)
    }

    pub(super) fn conversions(&self, color: &str) -> Vec<(String, String)> {
        let mut paths = Vec::new();
        // Keep DMA-BUF import on drivers with VA video processing. The
        // encoder can also upload system memory without a postprocessor.
        if self.va {
            paths.push((
                format!("video/x-raw(memory:DMABuf){color};video/x-raw{color}"),
                format!(
                    "vapostproc ! video/x-raw(memory:VAMemory),format={}{color}",
                    self.format
                ),
            ));
        }
        paths.push((format!("video/x-raw{color}"), self.system_conversion(color)));
        paths
    }
}

// Keep the GOP at about one second at the requested rate. OpenH264
// produces I/P frames only. Disable reordering on the other encoders.
fn h264(fps: u32) -> [Encoder; 4] {
    [
        Encoder::system(
            "BGRx",
            format!("nvh264enc tune=low-latency zerolatency=true bframes=0 gop-size={fps}"),
        ),
        Encoder::va("NV12", format!("vah264enc b-frames=0 key-int-max={fps}")),
        Encoder::system(
            "I420",
            format!(
                "x264enc tune=zerolatency speed-preset=veryfast bframes=0 key-int-max={fps} pass=qual quantizer=21"
            ),
        ),
        Encoder::system(
            "I420",
            format!("openh264enc complexity=low bitrate=8000000 gop-size={fps}"),
        ),
    ]
}

pub(super) fn encoders(codec: Codec, hdr: bool, fps: u32) -> Vec<Encoder> {
    let format = if hdr { "P010_10LE" } else { "NV12" };
    match codec {
        Codec::H264 => h264(fps).into(),
        Codec::Hevc => vec![
            Encoder::va(format, "vah265enc".into()),
            Encoder::system(format, "nvh265enc".into()),
        ],
        Codec::Av1 => vec![
            Encoder::va(format, "vaav1enc hierarchical-level=1".into()),
            Encoder::system(format, "nvav1enc".into()),
        ],
    }
}

/// System-memory BGRx to low-delay H.264. The caller supplies h264parse
/// and selects the packet format required by its sink. Each next() probes
/// only until it finds a working encoder.
pub(crate) fn h264_candidates(width: u32, height: u32, fps: u32) -> impl Iterator<Item = String> {
    let input = format!("video/x-raw,format=BGRx,width={width},height={height},framerate={fps}/1");
    h264(fps)
        .into_iter()
        .map(|enc| format!("{} ! {}", enc.system_conversion(""), enc.element))
        .filter(move |segment| {
            let graph = format!(
                "{input} ! {segment} ! h264parse ! video/x-h264,stream-format=byte-stream,alignment=au"
            );
            probe(&graph).unwrap_or(false)
        })
}

pub(super) fn probe(graph: &str) -> io::Result<bool> {
    // Even a black IDR can fill a pipe while we wait for EOS. Check for
    // actual parser output without blocking on stdout or accepting empty EOS.
    let output = tempfile::tempfile()?;
    let mut child = Command::new("gst-launch-1.0")
        .args([
            "-q",
            "--no-fault",
            "videotestsrc",
            "num-buffers=2",
            "pattern=black",
            "!",
        ])
        .args(graph.split_ascii_whitespace())
        .args(["!", "fdsink", "fd=1", "sync=false"])
        .stdin(Stdio::null())
        .stdout(output.try_clone()?)
        .stderr(Stdio::null())
        .spawn()?;
    let deadline = Instant::now() + Duration::from_millis(1500);
    loop {
        match child.try_wait() {
            Ok(Some(status)) => return Ok(status.success() && output.metadata()?.len() > 0),
            Ok(None) if Instant::now() < deadline => thread::sleep(Duration::from_millis(5)),
            result => {
                let _ = child.kill();
                child.wait()?;
                return result.map(|_| false);
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    #[ignore = "requires gst-launch-1.0, h264parse and a working H.264 encoder"]
    fn synthetic_probe_rejects_empty_and_stalled_output_and_can_retry() -> io::Result<()> {
        assert!(!probe("identity drop-probability=1.0")?);
        // sleep-time is in microseconds. This would write raw frames and
        // exit successfully if the probe waited indefinitely.
        assert!(!probe("identity sleep-time=3000000")?);
        assert!(h264_candidates(640, 360, 30).next().is_some());
        Ok(())
    }
}
