//! One KWin script and one private session-bus connection per snapshot.
use super::{CompositorSnapshot, SnapRect};
use anyhow::{Context, Result, ensure};
use geometry::{Bounds, Pixels, point, px, size};
use platform::BackendError;
use serde_json::Value;
use std::io::Write;
use std::sync::mpsc::{RecvTimeoutError, SyncSender, sync_channel};
use std::time::{Duration, Instant};
use wayland_client::protocol::{wl_callback, wl_registry};
use wayland_client::{Dispatch, QueueHandle};
use zbus::{Connection, block_on, message::Header, zvariant::OwnedValue as OwnedVariant};

const SCRIPTING: &str = "org.kde.kwin.Scripting";
const KWIN: &str = "org.kde.KWin";
const METHOD_TIMEOUT: Duration = Duration::from_millis(180);
const MAX_REPLY: usize = 1 << 20;

// Nested compositors can inherit the host session bus and KDE environment.
// Check the same global as ScreenShot2 before asking KWin to run anything.
#[derive(Default)]
struct Registry {
    plasma: bool,
    done: bool,
}

impl Dispatch<wl_registry::WlRegistry, ()> for Registry {
    fn event(
        state: &mut Self,
        _: &wl_registry::WlRegistry,
        event: wl_registry::Event,
        _: &(),
        _: &wayland_client::Connection,
        _: &QueueHandle<Self>,
    ) {
        if let wl_registry::Event::Global { interface, .. } = event {
            state.plasma |= interface == crate::capture::kwin::PLASMA_SHELL;
        }
    }
}

impl Dispatch<wl_callback::WlCallback, ()> for Registry {
    fn event(
        state: &mut Self,
        _: &wl_callback::WlCallback,
        _: wl_callback::Event,
        _: &(),
        _: &wayland_client::Connection,
        _: &QueueHandle<Self>,
    ) {
        state.done = true;
    }
}

pub(super) fn plasma_display(deadline: Instant) -> Result<bool> {
    let conn = wayland_client::Connection::connect_to_env()?;
    let mut queue = conn.new_event_queue();
    let mut registry = Registry::default();
    conn.display().get_registry(&queue.handle(), ());
    conn.display().sync(&queue.handle(), ());
    if !crate::wayland_wait::dispatch_until(
        &conn,
        &mut queue,
        &mut registry,
        deadline.saturating_duration_since(Instant::now()),
        |state| state.done,
    )? {
        return Err(RecvTimeoutError::Timeout.into());
    }
    Ok(registry.plasma)
}

struct Callback {
    owner: String,
    tx: SyncSender<Result<String>>,
}

#[zbus::interface(name = "world.fansionia.Shotori.WindowSnap")]
impl Callback {
    fn receive(&self, #[zbus(header)] header: Header<'_>, data: &str) -> zbus::fdo::Result<()> {
        if header.sender().map(|s| s.as_str()) != Some(self.owner.as_str()) {
            return Err(zbus::fdo::Error::AccessDenied("expected KWin".into()));
        }
        let reply = if data.len() <= MAX_REPLY {
            Ok(data.to_owned())
        } else {
            Err(anyhow::anyhow!("oversized KWin window snapshot"))
        };
        // A late or duplicate callback must never block the bus dispatcher.
        let _ = self.tx.try_send(reply);
        Ok(())
    }
}

fn bus_error(error: zbus::Error) -> anyhow::Error {
    use zbus::fdo::Error;
    if let zbus::Error::InputOutput(io) = &error
        && io.kind() == std::io::ErrorKind::TimedOut
    {
        return RecvTimeoutError::Timeout.into();
    }
    if let zbus::Error::FDO(e) = &error {
        match e.as_ref() {
            Error::Timeout(_) | Error::TimedOut(_) | Error::NoReply(_) => {
                return RecvTimeoutError::Timeout.into();
            }
            Error::AuthFailed(_) | Error::AccessDenied(_) => {
                return BackendError::PermissionDenied(SCRIPTING).into();
            }
            Error::ServiceUnknown(_)
            | Error::NameHasNoOwner(_)
            | Error::UnknownMethod(_)
            | Error::UnknownInterface(_)
            | Error::UnknownObject(_) => {
                return BackendError::Unsupported(SCRIPTING).into();
            }
            _ => {}
        }
    }
    anyhow::Error::new(error).context("querying KWin window metadata")
}

// KWin allocates /Scripting/ScriptN from the number of loaded scripts.
// Unloading out of order can reuse a live ID even with distinct plugin keys.
// Hold this name on our private connection until unload, across processes.
fn acquire_slot(conn: &Connection, deadline: Instant) -> Result<()> {
    use zbus::fdo::RequestNameFlags;
    const SLOT: &str = "world.fansionia.Shotori.KWinWindowSnap";
    while Instant::now() < deadline {
        match block_on(conn.request_name_with_flags(SLOT, RequestNameFlags::DoNotQueue.into())) {
            Ok(_) => return Ok(()),
            Err(zbus::Error::NameTaken) => std::thread::sleep(Duration::from_millis(4)),
            Err(error) => return Err(bus_error(error)),
        }
    }
    Err(RecvTimeoutError::Timeout.into())
}

pub(super) fn query(deadline: Instant) -> Result<CompositorSnapshot> {
    // Leave time to unload even if KWin never calls back.
    let receive_by = deadline - METHOD_TIMEOUT;
    if Instant::now() >= receive_by {
        return Err(RecvTimeoutError::Timeout.into());
    }
    let conn = crate::capture::kwin::connect(METHOD_TIMEOUT)?;
    let owner: String = block_on(conn.call_method(
        Some("org.freedesktop.DBus"),
        "/org/freedesktop/DBus",
        Some("org.freedesktop.DBus"),
        "GetNameOwner",
        &KWIN,
    ))
    .map_err(bus_error)?
    .body()
    .deserialize()?;
    let (tx, rx) = sync_channel(1);
    block_on(conn.object_server().at(
        "/WindowSnap",
        Callback {
            owner: owner.clone(),
            tx,
        },
    ))?;

    acquire_slot(&conn, receive_by - METHOD_TIMEOUT)?;

    // Show Desktop raises the shell over regular windows without minimizing them.
    let showing_desktop = block_on(conn.call_method(
        Some(owner.as_str()),
        "/KWin",
        Some("org.freedesktop.DBus.Properties"),
        "Get",
        &(KWIN, "showingDesktop"),
    ))
    .map_err(bus_error)?
    .body()
    .deserialize::<OwnedVariant>()?;
    let showing_desktop = bool::try_from(showing_desktop)?;
    let destination = conn.unique_name().context("missing session bus name")?;
    let script = write_script(destination.as_str(), showing_desktop)?;
    let path = script.to_str().context("non-UTF-8 KWin script path")?;
    let key = script
        .file_stem()
        .and_then(|s| s.to_str())
        .context("missing KWin script key")?;
    if Instant::now() + METHOD_TIMEOUT >= receive_by {
        return Err(RecvTimeoutError::Timeout.into());
    }
    let loaded = block_on(conn.call_method(
        Some(owner.as_str()),
        "/Scripting",
        Some(SCRIPTING),
        "loadScript",
        &(path, key),
    ))
    .and_then(|reply| reply.body().deserialize::<i32>());
    // A negative ID means this plugin key already belongs to another script.
    if matches!(loaded, Ok(id) if id < 0) {
        anyhow::bail!("KWin rejected the window snapshot script");
    }
    let result = loaded
        .map_err(bus_error)
        .and_then(|id| run(&conn, &owner, id, receive_by))
        .and_then(|()| rx.recv_timeout(receive_by.saturating_duration_since(Instant::now()))?);
    // Even a lost loadScript reply may have left a registration behind.
    // Address the original owner so a KWin restart cannot redirect cleanup.
    let cleanup = block_on(conn.call_method(
        Some(owner.as_str()),
        "/Scripting",
        Some(SCRIPTING),
        "unloadScript",
        &key,
    ));
    match cleanup.and_then(|reply| reply.body().deserialize::<bool>()) {
        Ok(true) => {}
        Ok(false) if result.is_err() => {} // A failed load may have registered nothing.
        Ok(false) => eprintln!("[shotori] KWin did not unload the window script"),
        Err(error) => eprintln!("[shotori] KWin window script cleanup failed: {error}"),
    }
    drop(script);
    drop(conn);
    parse(&result?)
}

fn write_script(destination: &str, showing_desktop: bool) -> Result<tempfile::TempPath> {
    let mut script = tempfile::Builder::new()
        .prefix("shotori-windowsnap-")
        .rand_bytes(16)
        .suffix(".js")
        .tempfile()?;
    writeln!(
        script,
        "const SHOTORI_DESTINATION = {};",
        serde_json::to_string(destination)?
    )?;
    writeln!(script, "const SHOTORI_SHOWING_DESKTOP = {showing_desktop};")?;
    script.write_all(include_bytes!("kwin.js"))?;
    Ok(script.into_temp_path())
}

fn run(conn: &Connection, owner: &str, id: i32, receive_by: Instant) -> Result<()> {
    if Instant::now() + METHOD_TIMEOUT >= receive_by {
        return Err(RecvTimeoutError::Timeout.into());
    }
    let object = format!("/Scripting/Script{id}");
    block_on(conn.call_method(
        Some(owner),
        object.as_str(),
        Some("org.kde.kwin.Script"),
        "run",
        &(),
    ))
    .map_err(bus_error)?;
    Ok(())
}

fn bounds(value: &Value) -> Option<Bounds<Pixels>> {
    let [x, y, w, h] = value.as_array()?.as_slice() else {
        return None;
    };
    let pixel = |v: &Value| {
        let n = v.as_f64()?;
        (i32::MIN as f64..=i32::MAX as f64)
            .contains(&n)
            .then_some(px(n as f32))
    };
    let rect = Bounds::new(point(pixel(x)?, pixel(y)?), size(pixel(w)?, pixel(h)?));
    (rect.right() > rect.left() && rect.bottom() > rect.top()).then_some(rect)
}

fn parse(data: &str) -> Result<CompositorSnapshot> {
    let data: Value = serde_json::from_str(data).context("invalid KWin snapshot")?;
    let mut screens = Vec::new();
    for screen in data["screens"].as_array().context("missing KWin screens")? {
        let name = screen["name"].as_str().context("missing KWin connector")?;
        ensure!(
            !name.is_empty() && !screens.iter().any(|(n, _)| *n == name),
            "invalid KWin connector"
        );
        screens.push((
            name,
            bounds(&screen["rect"]).context("invalid KWin screen bounds")?,
        ));
    }
    ensure!(!screens.is_empty(), "no KWin screens");
    let connected = |name: &str| screens.iter().any(|(n, _)| *n == name);
    let mut focused_output = data["screen"]
        .as_str()
        .filter(|name| connected(name))
        .map(str::to_owned);
    let mut rects = Vec::new();
    let windows = data["windows"]
        .as_array()
        .context("missing KWin window stack")?;
    let mut has_focus = false;
    for (rank, w) in windows.iter().enumerate() {
        let Some(frame) = bounds(&w["rect"]) else {
            continue;
        };
        // A real frame can cross outputs. Clip against each screen first to
        // reject frames in gaps, then keep one rectangle for hit tests and CLI.
        let Some(visible) = screens
            .iter()
            .map(|(_, screen)| frame.intersect(screen))
            .filter(|r| r.size.width > px(0.) && r.size.height > px(0.))
            .reduce(|a, b| a.union(&b))
        else {
            continue;
        };
        let active = w["active"] == true;
        if active {
            ensure!(!has_focus, "multiple active KWin windows");
            has_focus = true;
            if focused_output.is_none() {
                focused_output = w["output"]
                    .as_str()
                    .filter(|name| connected(name))
                    .map(str::to_owned);
            }
        }
        let pid = w["pid"]
            .as_u64()
            .and_then(|pid| u32::try_from(pid).ok())
            .filter(|&pid| pid > 0);
        rects.push(
            SnapRect::from_xywh(
                visible.left().into(),
                visible.top().into(),
                visible.size.width.into(),
                visible.size.height.into(),
                w["app"].as_str().unwrap_or_default().into(),
                active,
                rank as u64,
            )
            .with_independent_stacking()
            .with_unclipped_bounds(
                frame.left().into(),
                frame.top().into(),
                frame.size.width.into(),
                frame.size.height.into(),
            )
            .with_identity(pid, w["title"].as_str().unwrap_or_default().into()),
        );
    }
    Ok(CompositorSnapshot {
        rects,
        focused_output,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use platform::windowsnap::hit_test;
    use serde_json::json;

    fn desktop(windows: Value) -> Value {
        json!({
            "screens": [
                {"name":"left","rect":[-800,-50,800,600]},
                {"name":"right","rect":[0,100,1000,700]}
            ],
            "screen":"right",
            "windows":windows
        })
    }

    #[test]
    fn spanning_frame_keeps_fractional_edges_and_focus_below_a_float() {
        let data = desktop(json!([
            {"rect":[-50.25,120.5,125.75,60.5], "active":true, "output":"left",
             "app":"org.example.Editor", "pid":42, "title":"Notes"},
            {"rect":[-100,110,500,200], "active":false, "output":"right"}
        ]));
        let snapshot = parse(&data.to_string()).unwrap();
        assert_eq!(snapshot.focused_output.as_deref(), Some("right"));
        let active = snapshot.focused_window().unwrap();
        assert_eq!(
            (active.x, active.y, active.width, active.height),
            (-50.25, 120.5, 125.75, 60.5)
        );
        assert_eq!(active.pid, Some(42));
        assert_eq!(active.title, "Notes");
        assert_eq!(active.app_id, "org.example.Editor");
        assert_eq!(hit_test(&snapshot.rects, (-20., 130.)), Some(1));
        assert_eq!(hit_test(&snapshot.rects, (20., 130.)), Some(1));
    }

    #[test]
    fn offscreen_edges_are_clipped_and_gaps_cannot_claim_focus() {
        let data = desktop(json!([
            {"rect":[5,5,10,10],"active":true,"output":"right"},
            {"rect":[-820.5,-60,80,40],"pid":-1,"output":"left"},
            {"rect":[1,1,0,10]}, {"rect":[0,100,1e90,10]}, {"rect":[null,110,40,40]}
        ]));
        let snapshot = parse(&data.to_string()).unwrap();
        assert!(snapshot.focused_window().is_none());
        assert_eq!(snapshot.rects.len(), 1);
        let w = &snapshot.rects[0];
        assert_eq!((w.x, w.y, w.width, w.height), (-800., -50., 59.5, 30.));
        assert_eq!(w.unclipped_bounds.left(), px(-820.5));
        assert_eq!(w.pid, None);
    }

    #[test]
    fn empty_desktop_keeps_screen_and_only_visible_focus_can_supply_a_missing_hint() {
        let empty = parse(&desktop(json!([])).to_string()).unwrap();
        assert!(empty.rects.is_empty());
        assert_eq!(empty.focused_output.as_deref(), Some("right"));
        let mut data = desktop(json!([{"rect":[-60,120,50,60],"active":true,"output":"left"}]));
        data["screen"] = Value::Null;
        assert_eq!(
            parse(&data.to_string()).unwrap().focused_output.as_deref(),
            Some("left")
        );
        data["windows"][0]["active"] = json!(false);
        assert!(parse(&data.to_string()).unwrap().focused_output.is_none());
    }

    #[test]
    fn malformed_replies_and_ambiguous_focus_are_errors() {
        let w = json!({"rect":[-60,120,50,60],"active":true,"output":"left"});
        assert!(parse(&desktop(json!([w, w])).to_string()).is_err());
        let mut data = desktop(json!([]));
        data["screens"][1]["name"] = json!("left");
        assert!(parse(&data.to_string()).is_err());
        assert!(parse("{}").is_err());
        assert!(parse("{").is_err());
    }

    #[test]
    fn only_the_pinned_owner_can_fill_the_one_shot_callback() {
        let (tx, rx) = sync_channel(1);
        let callback = Callback {
            owner: ":1.42".into(),
            tx,
        };
        let call = |sender: &str, data: &str| {
            let msg = zbus::Message::method_call("/WindowSnap", "Receive")
                .unwrap()
                .sender(sender)
                .unwrap()
                .build(&data)
                .unwrap();
            callback.receive(msg.header(), data)
        };
        assert!(call(":1.43", "forged").is_err());
        call(":1.42", "first").unwrap();
        call(":1.42", "duplicate").unwrap();
        assert_eq!(rx.try_recv().unwrap().unwrap(), "first");
        assert!(rx.try_recv().is_err());
        call(":1.42", &"x".repeat(MAX_REPLY + 1)).unwrap();
        assert!(rx.try_recv().unwrap().is_err());
    }

    #[test]
    fn overlapping_scripts_have_private_names_and_independent_lifetimes() {
        use std::os::unix::fs::PermissionsExt;
        let first = write_script(":1.42", false).unwrap();
        let other = write_script(":1.43", false).unwrap();
        assert_ne!(first.file_stem(), other.file_stem());
        assert_eq!(first.metadata().unwrap().permissions().mode() & 0o077, 0);
        let path = first.to_path_buf();
        drop(first);
        assert!(!path.exists());
        assert!(std::fs::read_to_string(&other).unwrap().contains(":1.43"));
    }

    #[test]
    #[ignore = "requires an isolated D-Bus address in SHOTORI_TEST_BUS"]
    fn competing_connections_wait_for_script_unload_or_time_out() -> Result<()> {
        let address = std::env::var("SHOTORI_TEST_BUS")?;
        let connect = || {
            block_on(
                zbus::connection::Builder::address(address.as_str())?
                    .method_timeout(METHOD_TIMEOUT)
                    .build(),
            )
        };
        let first = connect()?;
        let second = connect()?;
        acquire_slot(&first, Instant::now() + METHOD_TIMEOUT)?;
        let busy = acquire_slot(&second, Instant::now() + Duration::from_millis(30));
        assert_eq!(
            busy.unwrap_err().downcast_ref(),
            Some(&RecvTimeoutError::Timeout)
        );
        drop(first);
        acquire_slot(&second, Instant::now() + METHOD_TIMEOUT)
    }

    #[test]
    fn denial_missing_service_and_timeout_remain_distinct() {
        use zbus::fdo::Error;
        let denied = bus_error(Error::AccessDenied("denied".into()).into());
        assert_eq!(
            denied.downcast_ref(),
            Some(&BackendError::PermissionDenied(SCRIPTING))
        );
        let missing = bus_error(Error::NameHasNoOwner("gone".into()).into());
        assert_eq!(
            missing.downcast_ref(),
            Some(&BackendError::Unsupported(SCRIPTING))
        );
        assert_eq!(
            query(Instant::now()).unwrap_err().downcast_ref(),
            Some(&RecvTimeoutError::Timeout)
        );
    }
}
