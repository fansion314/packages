use crate::exec::{self, Status};
use anyhow::{Context, Result};
use nix::libc;
use signal_hook::SigId;
use signal_hook::consts::{SIGINT, SIGQUIT, SIGTERM};
use std::fs::File;
use std::io::{self, Seek};
use std::os::unix::process::CommandExt;
use std::process::{Child, Command, Stdio};
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{Receiver, channel};
use std::thread::{self, JoinHandle};
use std::time::Duration;

pub(super) struct Queue {
    verified: Receiver<(usize, Verified)>,
    stop: Arc<AtomicBool>,
    worker: Option<JoinHandle<()>>,
    signals: Vec<SigId>,
    pub(super) end: usize,
}

pub(super) struct Verified {
    status: Result<Status>,
    stdout: File,
    stderr: File,
}

impl Queue {
    pub(super) fn start(commands: Vec<Command>, first: usize, fail_fast: bool) -> Result<Self> {
        let end = first + commands.len();
        let (send, verified) = channel();
        let mut queue = Self {
            verified,
            stop: Arc::new(AtomicBool::new(false)),
            worker: None,
            signals: Vec::new(),
            end,
        };
        for signal in [SIGINT, SIGTERM, SIGQUIT] {
            queue
                .signals
                .push(signal_hook::flag::register(signal, queue.stop.clone())?);
        }

        let group = ChildGroup::new()?;
        let stop = queue.stop.clone();
        queue.worker = Some(thread::Builder::new().spawn(move || {
            for (index, mut command) in (first..end).zip(commands) {
                if stop.load(Ordering::Relaxed) {
                    break;
                }
                let verified = match group.verify(&mut command, &stop) {
                    Ok(Some(verified)) => verified,
                    Ok(None) => break,
                    Err(err) => {
                        // No makepkg invocation took place for this entry. The
                        // consumer can verify it and the remaining entries serially.
                        log::debug!("could not buffer source verification: {err}");
                        break;
                    }
                };
                let failed = !verified
                    .status
                    .as_ref()
                    .is_ok_and(|status| status.code() == 0);
                if send.send((index, verified)).is_err() || (fail_fast && failed) {
                    break;
                }
            }
        })?);
        Ok(queue)
    }

    pub(super) fn verified(&self, index: usize) -> Option<Verified> {
        // A dependency failure may have skipped the foreground step for an
        // earlier base. Discard its speculative result in resolver order.
        for (position, verified) in &self.verified {
            if position == index {
                return Some(verified);
            }
            debug_assert!(position < index);
        }
        None
    }
}

impl Drop for Queue {
    fn drop(&mut self) {
        self.stop.store(true, Ordering::Relaxed);
        if let Some(worker) = self.worker.take() {
            let _ = worker.join();
        }
        for signal in self.signals.drain(..) {
            signal_hook::low_level::unregister(signal);
        }
    }
}

impl Verified {
    pub(super) fn replay(mut self) -> Result<Status> {
        self.stdout.rewind()?;
        self.stderr.rewind()?;
        io::copy(&mut self.stdout, &mut io::stdout().lock())?;
        io::copy(&mut self.stderr, &mut io::stderr().lock())?;
        self.status
    }
}

struct ChildGroup(Child);

impl ChildGroup {
    fn new() -> io::Result<Self> {
        // When the parent exits from an upstream signal handler, the pipe
        // closes and this watchdog stops makepkg and its download tools.
        Command::new("/bin/bash")
            .args(["-p", "-c", "read -r _; kill -KILL -- \"-$$\""])
            .stdin(Stdio::piped())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .process_group(0)
            .spawn()
            .map(Self)
    }

    fn stop(&self) {
        // The watchdog remains unreaped and reserves its process group ID.
        unsafe { libc::kill(-(self.0.id() as libc::pid_t), libc::SIGKILL) };
    }

    fn verify(&self, command: &mut Command, stop: &AtomicBool) -> io::Result<Option<Verified>> {
        let stdout = tempfile::tempfile()?;
        let stderr = tempfile::tempfile()?;
        command
            .stdin(Stdio::null())
            .stdout(stdout.try_clone()?)
            .stderr(stderr.try_clone()?)
            .process_group(self.0.id() as libc::pid_t);

        #[cfg(target_os = "linux")]
        let parent = std::process::id() as libc::pid_t;
        unsafe {
            command.pre_exec(move || {
                // An explicit read from /dev/tty must fail instead of stopping
                // the background process group and blocking the queue.
                if libc::signal(libc::SIGTTIN, libc::SIG_IGN) == libc::SIG_ERR {
                    return Err(io::Error::last_os_error());
                }
                #[cfg(target_os = "linux")]
                {
                    // Cover a parent exit while the new child joins the group.
                    if libc::prctl(
                        libc::PR_SET_PDEATHSIG,
                        libc::SIGKILL as libc::c_ulong,
                        0 as libc::c_ulong,
                        0 as libc::c_ulong,
                        0 as libc::c_ulong,
                    ) == -1
                    {
                        return Err(io::Error::last_os_error());
                    }
                    if libc::getppid() != parent {
                        return Err(io::Error::from_raw_os_error(libc::ESRCH));
                    }
                }
                Ok(())
            });
        }

        let status = exec::spawn(command).and_then(|mut child| {
            loop {
                if stop.load(Ordering::Relaxed) {
                    self.stop();
                    let _ = child.wait();
                    return Ok(Status(1));
                }
                match child.try_wait() {
                    Ok(Some(status)) => return Ok(Status(status.code().unwrap_or(1))),
                    Ok(None) => thread::sleep(Duration::from_millis(20)),
                    Err(err) => {
                        self.stop();
                        let _ = child.wait();
                        return Err(err).context("could not wait for makepkg");
                    }
                }
            }
        });

        Ok((!stop.load(Ordering::Relaxed)).then_some(Verified {
            status,
            stdout,
            stderr,
        }))
    }
}

impl Drop for ChildGroup {
    fn drop(&mut self) {
        self.stop();
        let _ = self.0.wait();
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::path::Path;

    fn script(dir: &Path, script: &str) -> Command {
        let mut command = Command::new("/bin/bash");
        command.current_dir(dir).args([
            "-p",
            "-c",
            &format!(
                "set -eu\nwait_for() {{\n\
                   for ((i=0; i<250; i++)); do\n\
                     [[ -f $1 ]] && return 0\n\
                     sleep .02\n\
                   done\n\
                   return 1\n\
                 }}\n{script}"
            ),
        ]);
        command
    }

    #[test]
    fn three_verifications_overlap_pkgver_and_build_in_order() {
        let dir = tempfile::tempdir().unwrap();
        let commands = vec![
            script(
                dir.path(),
                "if read -r line; then exit 1; fi; echo verify-a >> timeline",
            ),
            script(
                dir.path(),
                "wait_for pkgver; echo verify-b >> timeline; touch verified-b",
            ),
            script(
                dir.path(),
                "wait_for building; echo verify-c >> timeline; touch verified-c",
            ),
        ];
        let queue = Queue::start(commands, 0, false).unwrap();
        assert_eq!(queue.verified(0).unwrap().status.unwrap().code(), 0);

        let pkgver = script(
            dir.path(),
            "echo pkgver-a >> timeline; touch pkgver; wait_for verified-b",
        )
        .status()
        .unwrap();
        assert!(pkgver.success());
        let build = script(
            dir.path(),
            "echo build-a >> timeline; touch building; wait_for verified-c; echo built-a >> timeline",
        )
        .status()
        .unwrap();
        assert!(build.success());
        assert_eq!(queue.verified(1).unwrap().status.unwrap().code(), 0);
        assert_eq!(queue.verified(2).unwrap().status.unwrap().code(), 0);
        assert_eq!(
            std::fs::read_to_string(dir.path().join("timeline")).unwrap(),
            "verify-a\npkgver-a\nverify-b\nbuild-a\nverify-c\nbuilt-a\n"
        );
    }

    #[test]
    fn verification_failure_respects_fail_fast() {
        for fail_fast in [false, true] {
            let dir = tempfile::tempdir().unwrap();
            let queue = Queue::start(
                vec![
                    script(dir.path(), "exit 17"),
                    script(dir.path(), "touch second"),
                ],
                0,
                fail_fast,
            )
            .unwrap();
            assert_eq!(queue.verified(0).unwrap().status.unwrap().code(), 17);
            assert_eq!(queue.verified(1).is_none(), fail_fast);
            assert_eq!(dir.path().join("second").exists(), !fail_fast);
        }
    }

    #[test]
    fn dropping_queue_reaps_a_running_verifier() {
        let dir = tempfile::tempdir().unwrap();
        let queue = Queue::start(
            vec![script(dir.path(), "echo $$ > pid; touch ready; sleep 60")],
            0,
            true,
        )
        .unwrap();
        assert!(
            script(dir.path(), "wait_for ready")
                .status()
                .unwrap()
                .success()
        );
        let pid = std::fs::read_to_string(dir.path().join("pid"))
            .unwrap()
            .trim()
            .parse::<libc::pid_t>()
            .unwrap();
        drop(queue);
        assert_eq!(unsafe { libc::kill(pid, 0) }, -1);
        assert_eq!(io::Error::last_os_error().raw_os_error(), Some(libc::ESRCH));
    }
}
