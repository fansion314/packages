//! KWin ScreenShot2 returns already oriented QImage rows over a Unix pipe.
use std::collections::HashMap;
use std::io::{PipeReader, Read};
use std::os::fd::AsFd;
use std::time::{Duration, Instant};

use anyhow::{Context, Result, bail, ensure};
use platform::capture::OutputIdentity;
use platform::scroll::{RegionFrame, ScrollRect};
use rustix::event::PollFlags;
use wayland_client::protocol::wl_shm::Format;
use zbus::Connection;
use zbus::zvariant::{Fd, OwnedValue as OwnedVariant, Value as Variant};

use super::{BackendError, Capture, convert_to_rgba, shm_bytes_per_pixel, wayland::OutputState};
use crate::wayland_wait::wait_pipe;

// Check the connected compositor, since nested sessions can inherit KDE's environment.
pub(crate) const PLASMA_SHELL: &str = "org_kde_plasma_shell";
const SERVICE: &str = "org.kde.KWin.ScreenShot2";
const PATH: &str = "/org/kde/KWin/ScreenShot2";
const TIMEOUT: Duration = Duration::from_secs(10);

pub(crate) fn connect(timeout: Duration) -> Result<Connection> {
    zbus::block_on(
        zbus::connection::Builder::session()?
            .method_timeout(timeout)
            .build(),
    )
    .context("connecting to KWin on the session bus")
}

pub(super) fn freeze(outputs: Vec<OutputState>) -> Result<Vec<Capture>> {
    let connection = connect(TIMEOUT)?;
    // Request all displays together and preserve registry order for partial successes.
    std::thread::scope(|scope| {
        let mut jobs = Vec::new();
        for output in &outputs {
            jobs.push((
                output,
                scope.spawn(|| capture(&connection, Target::Screen(&output.name), TIMEOUT)),
            ));
        }
        let mut captures = Vec::new();
        let mut failure = None;
        for (output, job) in jobs {
            match job
                .join()
                .map_err(|_| anyhow::anyhow!("KWin capture worker panicked"))?
            {
                Ok((width, height, rgba)) => captures.push(Capture {
                    output_name: output.name.clone(),
                    identity: OutputIdentity::Native,
                    logical_pos: output.logical_pos,
                    logical_size: output.logical_size,
                    scale: output.scale,
                    transform: output.transform,
                    width,
                    height,
                    rgba,
                }),
                Err(error) => {
                    eprintln!(
                        "[shotori] KWin capture of {} failed: {error:#}",
                        output.name
                    );
                    failure = Some(error);
                }
            }
        }
        if captures.is_empty()
            && let Some(error) = failure
        {
            return Err(error);
        }
        Ok(captures)
    })
}

pub(crate) fn capture_region(
    connection: &Connection,
    origin: (i32, i32),
    rect: ScrollRect,
    timeout: Duration,
) -> Result<RegionFrame> {
    let area = ScrollRect {
        x: origin
            .0
            .checked_add(rect.x)
            .context("KWin area x overflow")?,
        y: origin
            .1
            .checked_add(rect.y)
            .context("KWin area y overflow")?,
        ..rect
    };
    let (width, height, rgba) = capture(connection, Target::Area(area), timeout)?;
    RegionFrame::new(rect, width, height, rgba)
}

enum Target<'a> {
    Screen(&'a str),
    Area(ScrollRect),
}

fn capture(
    connection: &Connection,
    target: Target<'_>,
    timeout: Duration,
) -> Result<(u32, u32, Vec<u8>)> {
    let deadline = Instant::now() + timeout;
    let (mut reader, writer) = std::io::pipe()?;
    let fd = Fd::from(&writer);
    let options = HashMap::from([("native-resolution", Variant::from(true))]);
    // KWin replies with the layout before its writer thread streams the pixels.
    let response = match target {
        Target::Screen(name) => {
            ensure!(!name.is_empty(), "KWin needs a native output name");
            zbus::block_on(connection.call_method(
                Some(SERVICE),
                PATH,
                Some(SERVICE),
                "CaptureScreen",
                &(name, options, fd),
            ))
        }
        Target::Area(r) => zbus::block_on(connection.call_method(
            Some(SERVICE),
            PATH,
            Some(SERVICE),
            "CaptureArea",
            &(
                r.x,
                r.y,
                u32::try_from(r.width)?,
                u32::try_from(r.height)?,
                options,
                fd,
            ),
        )),
    };
    drop(writer);
    let reply = response.map_err(capture_error)?;
    let metadata = reply
        .body()
        .deserialize::<HashMap<String, OwnedVariant>>()?;
    let layout = layout(&metadata)?;
    read_frame(&mut reader, layout, deadline)
}

fn capture_error(error: zbus::Error) -> anyhow::Error {
    use zbus::fdo::Error;
    let denied = match &error {
        zbus::Error::FDO(err) => match err.as_ref() {
            Error::ServiceUnknown(_) | Error::UnknownMethod(_) => {
                return BackendError::Unsupported(SERVICE).into();
            }
            Error::AccessDenied(_) => true,
            _ => false,
        },
        zbus::Error::MethodError(name, _, _) => matches!(
            name.as_str(),
            "org.kde.KWin.ScreenShot2.Error.NoAuthorized"
                | "org.kde.KWin.ScreenShot2.Error.NotAuthorized"
        ),
        _ => false,
    };
    if denied {
        anyhow::Error::new(BackendError::PermissionDenied(SERVICE))
            .context("KWin denied capture; check the installed shotori.desktop and its Exec path")
    } else {
        anyhow::Error::new(error).context("requesting KWin ScreenShot2 pixels")
    }
}

#[derive(Clone, Copy)]
struct ShmLayout {
    format: Format,
    width: i32,
    height: i32,
    stride: i32,
}

fn layout(fields: &HashMap<String, OwnedVariant>) -> Result<ShmLayout> {
    ensure!(
        fields.get("type").and_then(|v| <&str>::try_from(v).ok()) == Some("raw"),
        "expected raw KWin screenshot"
    );
    let number = |key: &str| -> Result<i32> {
        let value = fields
            .get(key)
            .with_context(|| format!("missing KWin {key}"))?;
        Ok(u32::try_from(value)?.try_into()?)
    };
    // QImage::Format on little-endian Linux. Desktop pixels are opaque.
    let format = match number("format")? {
        4..=6 => Format::Xrgb8888,   // RGB32, ARGB32, ARGB32_Premultiplied
        16..=18 => Format::Xbgr8888, // RGBX8888, RGBA8888, RGBA8888_Premultiplied
        13 => Format::Bgr888,        // RGB888
        29 => Format::Rgb888,        // BGR888
        other => bail!("unsupported KWin QImage format {other}"),
    };
    let width = number("width")?;
    let height = number("height")?;
    let stride = number("stride")?;
    let bpp = shm_bytes_per_pixel(format).context("unsupported KWin pixel layout")?;
    ensure!(
        width > 0
            && height > 0
            && i64::from(stride) >= i64::from(width) * bpp as i64
            && i64::from(stride) * i64::from(height) <= platform::MAX_IMAGE_BYTES as i64,
        "invalid KWin screenshot dimensions"
    );
    Ok(ShmLayout {
        format,
        width,
        height,
        stride,
    })
}

fn read_frame(
    reader: &mut PipeReader,
    layout: ShmLayout,
    deadline: Instant,
) -> Result<(u32, u32, Vec<u8>)> {
    let ShmLayout {
        width,
        height,
        stride,
        format,
        ..
    } = layout;
    let size = stride as usize * height as usize;
    ensure!(
        size as u64 <= platform::MAX_IMAGE_BYTES,
        "KWin screenshot exceeds 128 MiB"
    );
    let mut bytes = vec![0; size];
    let mut offset = 0;
    while offset < size {
        wait_pipe(
            reader.as_fd(),
            PollFlags::IN,
            deadline.saturating_duration_since(Instant::now()),
        )
        .context("waiting for KWin screenshot data")?;
        match reader.read(&mut bytes[offset..]) {
            Ok(0) => bail!("incomplete KWin screenshot ({offset}/{size} bytes)"),
            Ok(n) => offset += n,
            Err(error) if error.kind() == std::io::ErrorKind::Interrupted => continue,
            Err(error) => return Err(error.into()),
        }
    }
    let rgba = convert_to_rgba(&bytes, format, width, height, stride, false);
    Ok((width as u32, height as u32, rgba))
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Write;

    fn metadata(format: u32) -> HashMap<String, OwnedVariant> {
        HashMap::from([
            ("type".into(), zbus::zvariant::Str::from("raw").into()),
            ("format".into(), format.into()),
            ("width".into(), 1u32.into()),
            ("height".into(), 2u32.into()),
            ("stride".into(), 8u32.into()),
        ])
    }

    #[test]
    fn bus_errors_preserve_the_backend_failure_kind() {
        use zbus::fdo::Error;
        for (error, expected) in [
            (
                Error::AccessDenied(String::new()),
                BackendError::PermissionDenied(SERVICE),
            ),
            (
                Error::ServiceUnknown(String::new()),
                BackendError::Unsupported(SERVICE),
            ),
        ] {
            assert_eq!(capture_error(error.into()).downcast_ref(), Some(&expected));
        }
        assert!(
            capture_error(zbus::Error::InvalidReply)
                .downcast_ref::<BackendError>()
                .is_none()
        );
    }

    #[test]
    fn qt_rows_are_opaque_and_skip_padding() {
        for (format, expected) in [
            (6, [3, 2, 1, 255, 6, 5, 4, 255]),
            (17, [1, 2, 3, 255, 4, 5, 6, 255]),
        ] {
            let (mut reader, mut writer) = std::io::pipe().unwrap();
            writer
                .write_all(&[1, 2, 3, 0, 9, 9, 9, 9, 4, 5, 6, 0, 9, 9, 9, 9])
                .unwrap();
            let frame = read_frame(
                &mut reader,
                layout(&metadata(format)).unwrap(),
                Instant::now() + TIMEOUT,
            )
            .unwrap();
            assert_eq!(frame, (1, 2, expected.to_vec()));
        }
    }

    #[test]
    fn invalid_layouts_and_incomplete_or_stalled_writers_fail() {
        assert!(layout(&metadata(0)).is_err());
        let mut bad = metadata(4);
        for stride in [3u32, i32::MAX as u32, u32::MAX] {
            bad.insert("stride".into(), stride.into());
            assert!(layout(&bad).is_err());
        }
        let layout = layout(&metadata(4)).unwrap();
        let (mut reader, writer) = std::io::pipe().unwrap();
        assert!(read_frame(&mut reader, layout, Instant::now()).is_err());
        drop(writer);
        assert!(read_frame(&mut reader, layout, Instant::now() + TIMEOUT).is_err());
    }
}
