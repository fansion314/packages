#!/usr/bin/python3
"""Benchmark pinned multi-package AUR upgrades on a non-root CachyOS host."""

import argparse
import collections
import hashlib
import http.server
import json
import os
from pathlib import Path
import platform
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import parse_qs, urlsplit


FIXTURES = (
    ("vicinae-bin", "f39412f", "0d6eff4"),
    ("unisic-bin", "d678654", "6bbca66"),
    ("honk-core-bin", "3b7f281", "0798425"),
)
TOOLS = ("bwrap", "fakeroot", "git", "makepkg", "pacman", "pacman-conf", "paru", "python3", "vercmp")
PACMAN_CONF = "/etc/pacman.conf"
MAKEPKG_CONF = "/tools/makepkg.conf"
TRIAL_TIMEOUT_SECONDS = 3600
SETUP_TIMEOUT_SECONDS = 120


class BenchError(Exception):
    pass


def checked(command, *, cwd=None, env=None):
    result = subprocess.run(
        command, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, errors="replace",
        timeout=SETUP_TIMEOUT_SECONDS, check=False,
    )
    if result.returncode:
        details = (result.stdout + result.stderr).strip()
        raise BenchError(f"{list(map(str, command))} exited {result.returncode}\n{details}")
    return result.stdout


def makepkg_stage(args):
    shorts = "".join(arg[1:] for arg in args if arg.startswith("-") and not arg.startswith("--"))
    if "--verifysource" in args:
        return "verify"
    if "--packagelist" in args:
        return "packagelist"
    if "--printsrcinfo" in args:
        return "srcinfo"
    if "--nobuild" in args or "o" in shorts:
        return "prepare"
    return "build"


def trace(event):
    event.update(wall_ns=time.time_ns(), monotonic_ns=time.monotonic_ns())
    line = (json.dumps(event, ensure_ascii=True) + "\n").encode()
    fd = os.open("/work/events.jsonl", os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        os.write(fd, line)
    finally:
        os.close(fd)


def instrumented_makepkg(args):
    event = {"id": os.getpid(), "package": Path.cwd().name,
             "phase": makepkg_stage(args), "argv": args}
    trace(dict(event, event="start"))
    returncode = None
    try:
        returncode = subprocess.call(["/usr/bin/makepkg", *args])
        return returncode if returncode >= 0 else 128 - returncode
    finally:
        trace(dict(event, event="end", returncode=returncode))


def isolated_pacman(args):
    # Paru supplies this pair itself. makepkg's dependency queries do not.
    if args[:2] == ["--config", PACMAN_CONF]:
        args = args[2:]
    operation = args[0] if args else ""
    short_op = operation[:2] if not operation.startswith("--") else operation
    real = ["/usr/bin/pacman", "--config", PACMAN_CONF]
    if short_op in ("-Q", "--query", "-T", "--deptest", "--version", "-V"):
        command = real + args
    elif operation == "--sync":
        # Only the targetless refresh of the read-only repository fixture.
        allowed = {"--noconfirm", "--color=never", "-y", "-u", "--refresh", "--sysupgrade", "--"}
        if not Path("/work/frozen").is_dir() or any(flag not in allowed for flag in args[1:]):
            raise BenchError(f"unexpected repository action {args!r}")
        command = ["/usr/bin/fakeroot", *real, *args]
    elif short_op in ("-U", "--upgrade", "-D", "--database"):
        allowed = {"--noconfirm", "--dbonly", "--asdeps", "--asexplicit", "--color=never"}
        flags, separator, targets = [], False, []
        for arg in args[1:]:
            if separator:
                targets.append(arg)
            elif arg == "--":
                separator = True
            else:
                flags.append(arg)
        if (operation not in ("-U", "--upgrade", "-D", "--database") or not targets
                or any(flag not in allowed for flag in flags)):
            raise BenchError(f"unsupported isolated pacman transaction: {args!r}")
        if short_op in ("-U", "--upgrade"):
            for target in targets:
                path = Path(target).resolve(strict=True)
                if path.parent != Path("/work/packages") or not path.is_file():
                    raise BenchError(f"transaction target is outside the artifact directory: {target}")
            real += [operation, "--noscriptlet"]
        else:
            if not {"--asdeps", "--asexplicit"}.intersection(flags):
                raise BenchError(f"unsupported isolated pacman database operation: {args!r}")
            real += [operation]
        command = ["/usr/bin/fakeroot", *real, *flags, "--", *targets]
    else:
        raise BenchError(f"unsupported pacman command {args!r}; dependencies must be in the host snapshot")
    os.execv(command[0], command)


def sandbox_command(setup, work, command, *, cache=None, fixtures=(), cwd="/work"):
    uid, gid = str(os.getuid()), str(os.getgid())
    env = {
        "HOME": "/work/home", "XDG_CACHE_HOME": "/work/home/.cache",
        "XDG_CONFIG_HOME": "/work/home/.config", "XDG_STATE_HOME": "/work/home/.local/state",
        "PATH": "/tools:/usr/bin", "USER": "bench", "LOGNAME": "bench", "SHELL": "/usr/bin/bash",
        "LANG": "C", "LC_ALL": "C", "TZ": "UTC", "TERM": "dumb", "TMPDIR": "/tmp",
        "PARU_CONF": "/work/paru.conf", "PACMAN": "/tools/pacman",
        "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_TERMINAL_PROMPT": "0",
        # UID 0 is unmapped in this namespace. Keep owner changes in faked.
        "PYTHONDONTWRITEBYTECODE": "1", "FAKEROOTDONTTRYCHOWN": "1",
    }
    args = [
        "/usr/bin/bwrap", "--unshare-user", "--uid", uid, "--gid", gid, "--disable-userns",
        "--unshare-pid", "--unshare-ipc", "--unshare-uts", "--unshare-cgroup-try",
        "--cap-drop", "ALL", "--new-session", "--die-with-parent", "--clearenv",
        "--overlay-src", "/usr", "--tmp-overlay", "/usr",
        "--symlink", "usr/bin", "/bin", "--symlink", "usr/bin", "/sbin",
        "--symlink", "usr/lib", "/lib", "--symlink", "usr/lib", "/lib64",
        "--proc", "/proc", "--dev", "/dev", "--perms", "1777", "--tmpfs", "/tmp",
        "--ro-bind", str(setup / "bin"), "/tools", "--bind", str(work), "/work",
        "--ro-bind", str(work / "pacman.conf"), PACMAN_CONF,
        "--ro-bind", str(setup / "passwd"), "/etc/passwd",
        "--ro-bind", str(setup / "group"), "/etc/group",
        "--ro-bind", str(setup / "empty"), "/usr/share/libalpm/hooks",
    ]
    # Mount the effective resolver file rather than its symlink into host /run.
    for name in ("resolv.conf", "hosts", "nsswitch.conf", "ld.so.cache", "ssl", "ca-certificates",
                 "pki", "makepkg.conf", "makepkg.conf.d"):
        origin = Path("/etc") / name
        if origin.exists():
            args.extend(("--ro-bind", str(origin.resolve()), str(origin)))
    if cache is not None:
        args.extend(("--ro-bind", str(cache), "/bench-cache"))
    for name, path in fixtures:
        args.extend(("--ro-bind", str(path), f"/{name}", "--symlink", name, f"/{name}.git"))
    for key, value in env.items():
        args.extend(("--setenv", key, value))
    return [*args, "--chdir", cwd, "--", *command]


def pacman_config(repos):
    options = (
        "[options]\nRootDir = /work/root\nDBPath = /work/db\n"
        "CacheDir = /work/pacman-cache\nLogFile = /work/pacman.log\n"
        "GPGDir = /work/pacman-gnupg\nHookDir = /work/no-hooks\n"
        # The sync DBs are local metadata snapshots, not network sources.
        "Architecture = auto\nSigLevel = Required DatabaseOptional\nLocalFileSigLevel = Optional\n"
    )
    return options + "".join(f"\n[{repo}]\n" for repo in repos)


def new_work(work, repos=(), database=None):
    work.mkdir()
    for directory in ("home", "root", "pacman-cache", "pacman-gnupg", "no-hooks", "sources", "packages"):
        (work / directory).mkdir(mode=0o700)
    for hook in ("90-honk-core-restart.hook", "vicinae.hook"):
        (work / "no-hooks" / hook).symlink_to("/dev/null")
    if database is None:
        (work / "db" / "local").mkdir(parents=True)
    else:
        shutil.copytree(database, work / "db")
    (work / "pacman.conf").write_text(pacman_config(repos), encoding="utf-8")
    (work / "paru.conf").write_text("[options]\n", encoding="utf-8")


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def setup_tools(setup, pura):
    tools = setup / "bin"
    tools.mkdir(parents=True)
    (setup / "empty").mkdir()
    uid, gid = os.getuid(), os.getgid()
    (setup / "passwd").write_text(f"root:x:0:0:root:/root:/usr/bin/bash\nbench:x:{uid}:{gid}:bench:/work/home:/usr/bin/bash\n")
    (setup / "group").write_text(f"root:x:0:\nbench:x:{gid}:\n")
    driver = tools / "bench-driver"
    shutil.copyfile(Path(__file__).resolve(), driver)
    driver.chmod(0o755)
    for alias in ("makepkg", "pacman", "sudo"):
        (tools / alias).symlink_to(driver.name)
    (tools / "makepkg.conf").write_text(
        "source /etc/makepkg.conf\n"
        "unset BUILDDIR SRCPKGDEST LOGDEST\n"
        "SRCDEST=/work/sources\nPKGDEST=/work/packages\n",
        encoding="utf-8",
    )
    details = {}
    for which, source in (("paru", Path("/usr/bin/paru")), ("pura", pura)):
        target = tools / f"helper-{which}"
        shutil.copyfile(source, target)
        target.chmod(0o755)
        details[which] = {"path": str(source), "sha256": sha256(target)}
    return details


def srcinfo(text):
    sections = {}
    key = None
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        attr, sep, value = line.partition("=")
        if not sep or not attr.strip():
            raise BenchError(f"invalid .SRCINFO line: {line!r}")
        attr, value = attr.strip(), value.strip()
        if attr in ("pkgbase", "pkgname"):
            key = (attr, value)
            if not value or key in sections:
                raise BenchError(f"invalid .SRCINFO section: {key!r}")
            sections[key] = {}
        elif key is None:
            raise BenchError(".SRCINFO field outside a section")
        else:
            sections[key].setdefault(attr, []).append(value)
    return sections


def package_metadata(sections, name, arch):
    try:
        base = sections["pkgbase", name]
        package = sections["pkgname", name]
        (pkgver,), (pkgrel,) = base["pkgver"], base["pkgrel"]
        (epoch,) = base.get("epoch", ["0"])
    except (KeyError, ValueError) as error:
        raise BenchError(f".SRCINFO lacks the expected {name} package and version") from error
    if not re.fullmatch(r"[A-Za-z0-9_.+~]+", pkgver) or not re.fullmatch(r"[0-9.]+", pkgrel) or not epoch.isdecimal():
        raise BenchError(f"invalid Arch package version fields: {epoch!r}, {pkgver!r}, {pkgrel!r}")

    def values(attr):
        generic = package.get(attr, base.get(attr, []))
        specific = package.get(f"{attr}_{arch}", base.get(f"{attr}_{arch}", []))
        return list(dict.fromkeys(value for value in generic + specific if value))

    def first(attr):
        return next(iter(values(attr)), None)

    arches = values("arch")
    if "any" not in arches and arch not in arches:
        raise BenchError(f"{name} does not support {arch}: {arches}")
    return {
        "version": (f"{epoch}:" if int(epoch) else "") + f"{pkgver}-{pkgrel}",
        "arch": "any" if "any" in arches else arch, "description": first("pkgdesc"), "url": first("url"),
        **{key: values(key) for key in (
            "groups", "license", "depends", "makedepends", "checkdepends", "optdepends",
            "provides", "conflicts", "replaces", "source", "validpgpkeys",
        )},
    }


def pin_fixture(setup, scratch, cache, entry, arch):
    name, *revisions = entry
    if not (cache / ".git").is_dir():
        raise BenchError(f"cached Git checkout is missing: {cache}")
    work = scratch / name
    new_work(work)
    def sandbox_git(*args):
        return checked(sandbox_command(setup, work, ["/usr/bin/git", *args], cache=cache))

    bare = "/work/pinned"
    sandbox_git("init", "--bare", "--initial-branch=master", bare)
    commits = [sandbox_git("-C", "/bench-cache", "rev-parse", "--verify", f"{rev}^{{commit}}").strip()
               for rev in revisions]
    sandbox_git("-C", bare, "fetch", "--no-tags",
                "--upload-pack=git -c uploadpack.allowAnySHA1InWant=true upload-pack", "/bench-cache",
                f"{commits[0]}:refs/bench/first", f"{commits[1]}:refs/bench/second")

    def isolated(*args, cwd="/work"):
        return checked(sandbox_command(setup, work, list(args), cwd=cwd))

    isolated("/usr/bin/git", "clone", "--no-checkout", "--no-local", bare, "/work/recipe")
    for index, commit in enumerate(commits):
        isolated("/usr/bin/git", "-C", "/work/recipe", "fetch", "--no-tags", bare,
                 f"refs/bench/{('first', 'second')[index]}")
        isolated("/usr/bin/git", "-C", "/work/recipe", "checkout", "--detach", "--force", commit)
        committed = isolated("/usr/bin/git", "-C", "/work/recipe", "show", "HEAD:.SRCINFO")
        generated = isolated("/usr/bin/makepkg", "--config", MAKEPKG_CONF, "--printsrcinfo", cwd="/work/recipe")
        committed_fields = srcinfo(committed)
        if committed_fields != srcinfo(generated):
            raise BenchError(f"{name} {commit}: committed .SRCINFO differs from makepkg --printsrcinfo")
        metadata = package_metadata(committed_fields, name, arch)
        timestamp = isolated("/usr/bin/git", "-C", "/work/recipe", "show", "-s", "--format=%ct", commit)
        yield dict(metadata, commit=commit, commit_time=int(timestamp),
                   srcinfo_sha256=hashlib.sha256(committed.encode()).hexdigest())


def snapshot_database(destination):
    db = Path("/var/lib/pacman")
    if (db / "db.lck").exists():
        raise BenchError("host pacman database is in use; benchmark requires an idle database to take its copy")
    repos = checked(["/usr/bin/pacman-conf", "--repo-list"]).splitlines()
    if any(not re.fullmatch(r"[A-Za-z0-9_.+-]+", repo) for repo in repos):
        raise BenchError(f"unexpected pacman repo names: {repos!r}")
    shutil.copytree(db / "local", destination / "local")
    (destination / "sync").mkdir()
    copied = []
    for repo in repos:
        source = db / "sync" / f"{repo}.db"
        if source.is_file():
            shutil.copyfile(source, destination / "sync" / source.name)
            copied.append(repo)
    if (db / "db.lck").exists():
        raise BenchError("host pacman database became busy while taking its copy")
    return copied


def database_names(local):
    for desc in local.glob("*/desc"):
        match = re.search(r"^%NAME%\n([^\n]+)$", desc.read_text(encoding="utf-8", errors="replace"), re.M)
        if match:
            yield match[1], desc.parent


def seed_old_metadata(database, pins):
    local = database / "local"
    for name, entry in database_names(local):
        if name in pins:
            shutil.rmtree(entry)
    for name, pin in pins.items():
        old = pin["old"]
        fields = {
            "NAME": [name], "BASE": [name], "VERSION": [old["version"]], "ARCH": [old["arch"]],
            "DESC": [old["description"]], "URL": [old["url"]], "REASON": ["0"],
            "BUILDDATE": [str(old["commit_time"])], "INSTALLDATE": [str(old["commit_time"])],
            "SIZE": ["0"], "VALIDATION": ["none"], "GROUPS": old["groups"], "LICENSE": old["license"],
            **{attr.upper(): old[attr] for attr in ("depends", "optdepends", "provides", "conflicts", "replaces")},
        }
        entry = local / f"{name}-{old['version']}"
        entry.mkdir()
        desc = "".join(f"%{field}%\n" + "\n".join(values) + "\n\n"
                       for field, values in fields.items() if values and values[0] is not None)
        (entry / "desc").write_text(desc, encoding="utf-8")
        (entry / "files").write_text("%FILES%\n\n", encoding="utf-8")


def rpc_entry(name, pin, index):
    new = pin["new"]
    return {
        "ID": index, "PackageBaseID": index, "Name": name, "PackageBase": name,
        "Version": new["version"], "Description": new["description"], "URL": new["url"],
        "NumVotes": 0, "Popularity": 0.0, "OutOfDate": None, "Maintainer": "fixture",
        "FirstSubmitted": min(pin["old"]["commit_time"], new["commit_time"]), "LastModified": new["commit_time"],
        **{rpc_key: new[src_key] for rpc_key, src_key in (
            ("Depends", "depends"), ("MakeDepends", "makedepends"), ("CheckDepends", "checkdepends"),
            ("OptDepends", "optdepends"), ("Provides", "provides"), ("Conflicts", "conflicts"),
            ("Replaces", "replaces"), ("Groups", "groups"), ("License", "license"),
        )},
    }


class RpcHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_GET(self):
        self.respond({})

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        if not 0 <= length <= 1024 * 1024:
            self.send_error(413)
            return
        self.respond(parse_qs(self.rfile.read(length).decode("utf-8")))

    def respond(self, form):
        request = urlsplit(self.path)
        fields = parse_qs(request.query) | form
        parts = request.path.strip("/").split("/")
        kind = fields.get("type", [parts[2] if len(parts) > 2 else ""])[0]
        names = fields.get("arg[]", fields.get("arg", parts[3:]))
        packages = self.server.packages
        if parts[0] != "rpc" or kind not in ("info", "multiinfo", "search"):
            self.send_error(404)
            return
        if kind == "search":
            query = next(iter(names), "")
            by = fields.get("by", ["name-desc"])[0]
            if by == "provides":
                results = [pkg for pkg in packages.values() if any(
                    re.split(r"[<>=]", provision, maxsplit=1)[0] == query for provision in pkg["Provides"]
                )]
            else:
                results = [pkg for name, pkg in packages.items() if query.casefold() in name.casefold()]
        else:
            results = [packages[name] for name in dict.fromkeys(names) if name in packages]
        self.server.requests.append({"kind": kind, "requested_count": len(names),
                                     "result_names": [pkg["Name"] for pkg in results], "wall_ns": time.time_ns()})
        data = json.dumps({"version": 5, "type": "search" if kind == "search" else "multiinfo",
                           "results": results, "resultcount": len(results)}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def paru_config(port):
    return (
        "[options]\nSkipReview\nPgpFetch\n"
        "AurUrl = file:///\n"
        f"AurRpcUrl = http://127.0.0.1:{port}/rpc\n"
        "CloneDir = /work/home/.cache/paru/clone\n"
        f"PacmanConf = {PACMAN_CONF}\nMakepkgConf = {MAKEPKG_CONF}\n"
        "[bin]\nPacman = /tools/pacman\nPacmanConf = /usr/bin/pacman-conf\n"
        "Makepkg = /tools/makepkg\nSudo = /tools/sudo\nGit = /usr/bin/git\n"
    )


def get_installed(setup, work, pins, *, foreign=False):
    args = ["/tools/pacman", "-Qm"] if foreign else ["/tools/pacman", "-Q", "--", *pins]
    output = checked(sandbox_command(setup, work, args))
    return {name: version for line in output.splitlines() if " " in line
            for name, version in [line.split(maxsplit=1)] if name in pins}


def read_trace(work):
    path = work / "events.jsonl"
    events, errors = [], []
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError:
                errors.append(f"unreadable makepkg trace line: {line!r}")
    events.sort(key=lambda event: event["monotonic_ns"])
    active = {}
    counts = collections.Counter()
    peak = dict.fromkeys(("verify", "prepare", "build", "verify_or_build"), 0)
    order = []
    for event in events:
        phase, key = event["phase"], event["id"]
        if event["event"] == "start":
            active[key] = event
            counts[phase] += 1
            if phase in peak:
                peak[phase] = max(peak[phase], counts[phase])
            peak["verify_or_build"] = max(peak["verify_or_build"], counts["verify"] + counts["build"])
            order.append({"package": event["package"], "phase": phase, "wall_ns": event["wall_ns"]})
        elif key in active:
            started = active.pop(key)
            counts[phase] -= 1
            event["elapsed_ns"] = event["monotonic_ns"] - started["monotonic_ns"]
            if event["returncode"] != 0:
                errors.append(f"{event['package']} {phase} exited {event['returncode']}")
        else:
            errors.append(f"makepkg trace end without a start: {key}")
    errors.extend(f"{event['package']} {event['phase']} has no ending timestamp" for event in active.values())
    return {"events": events, "start_order": order, "peak_concurrency": peak}, errors


def trial(setup, work, repo_names, database, fixtures, pins, result_dir, label, helper, config, requests, syu):
    log_name = f"{label}-{helper}.log"
    result = {"helper": helper, "log": log_name, "errors": [], "returncode": None,
              "argv": [f"/tools/helper-{helper}", "-Syu" if syu else "-Sua", "--noconfirm", "--color", "never"]}
    offset = len(requests)
    fixture_paths = [(name, fixtures[name]) for name in pins]
    try:
        new_work(work, repo_names, database)
        if syu:
            # Exercise the full upgrade entry point with frozen repository
            # metadata. Only the selected AUR packages have updates.
            shutil.copytree(work / "db/sync", work / "frozen")
            text = pacman_config(()).rstrip() + "\n"
            for repo in repo_names:
                text += f"\n[{repo}]\nUsage = Sync Search\nServer = file:///work/frozen\n"
            (work / "pacman.conf").write_text(text, encoding="utf-8")
        (work / "paru.conf").write_text(config, encoding="utf-8")
        seed_old_metadata(work / "db", pins)
        before = get_installed(setup, work, pins, foreign=True)
        result["versions_before"] = before
        expected_old = {name: pin["old"]["version"] for name, pin in pins.items()}
        if before != expected_old:
            raise BenchError(f"pacman does not see exactly the intended old foreign versions: {before!r}")
        print(f"{label} {helper}: {', '.join(pins)}", flush=True)
        command = sandbox_command(setup, work, result["argv"], fixtures=fixture_paths)
        with (result_dir / log_name).open("wb") as log:
            result["started_wall_ns"] = time.time_ns()
            started = time.monotonic_ns()
            try:
                completed = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=log,
                                           stderr=subprocess.STDOUT, timeout=TRIAL_TIMEOUT_SECONDS, check=False)
                result["returncode"] = completed.returncode
                if completed.returncode:
                    result["errors"].append(f"helper exited {completed.returncode}")
                if b"error: command failed to execute correctly" in (result_dir / log_name).read_bytes():
                    result["errors"].append("an installation hook failed")
            except subprocess.TimeoutExpired:
                result["errors"].append(f"helper timed out after {TRIAL_TIMEOUT_SECONDS} seconds")
            finally:
                result["elapsed_ns"] = time.monotonic_ns() - started
                result["ended_wall_ns"] = time.time_ns()

        result["versions_after"] = get_installed(setup, work, pins)
        expected_new = {name: pin["new"]["version"] for name, pin in pins.items()}
        if result["versions_after"] != expected_new:
            result["errors"].append(f"isolated installed versions do not match {expected_new!r}")
        else:
            result["file_check"] = checked(sandbox_command(
                setup, work, ["/tools/pacman", "-Qk", "--", *pins])).splitlines()
            if not (work / "root/usr").is_dir():
                result["errors"].append("installation did not populate the disposable root")
        result["checkout_commits"] = {}
        for name, pin in pins.items():
            clone = "/work/home/.cache/paru/clone/" + name
            if not (work / clone.removeprefix("/work/") / ".git").is_dir():
                result["errors"].append(f"pinned checkout missing for {name}")
                continue
            commit = checked(sandbox_command(setup, work, ["/usr/bin/git", "-C", clone, "rev-parse", "HEAD"])).strip()
            result["checkout_commits"][name] = commit
            if commit != pin["new"]["commit"]:
                result["errors"].append(f"checkout for {name} is {commit}, expected {pin['new']['commit']}")
    except (BenchError, OSError, ValueError, subprocess.TimeoutExpired) as error:
        result["errors"].append(str(error))
    result["makepkg"], trace_errors = read_trace(work)
    result["errors"].extend(trace_errors)
    trace_data = result["makepkg"]
    order = trace_data["start_order"]
    verify = [e["package"] for e in order if e["phase"] == "verify"]
    builds = [e["package"] for e in order if e["phase"] == "build"]
    peak = trace_data["peak_concurrency"]
    if verify != builds or sorted(builds) != sorted(pins):
        result["errors"].append(f"unexpected download / build order: {verify}, {builds}")
    if peak["verify"] != 1 or peak["build"] != 1 or peak["verify_or_build"] != (2 if helper == "pura" else 1):
        result["errors"].append(f"unexpected pipeline concurrency: {peak}")
    built = {event["package"] for event in result["makepkg"]["events"]
             if event["phase"] == "build" and event["event"] == "end" and event["returncode"] == 0}
    if built != set(pins):
        result["errors"].append(f"successful makepkg build set {sorted(built)} differs from {list(pins)}")
    result["rpc_requests"] = requests[offset:]
    result["ok"] = not result["errors"]
    return result


def write_report(result_dir, report):
    pending = result_dir / ".results.json.tmp"
    pending.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    pending.replace(result_dir / "results.json")


def run_cohort(args, setup, scratch, database, repos, fixture_paths, pins, result_dir, report):
    label = f"{len(pins)}-packages"
    group = {"name": label, "packages": list(pins), "pairs": [], "completed_pairs": 0}
    report["cohorts"].append(group)
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), RpcHandler) as server:
        server.packages = {name: rpc_entry(name, pin, index) for index, (name, pin) in enumerate(pins.items(), 1)}
        server.requests = []
        group["paru_conf"] = paru_config(server.server_port)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            for number in range(1, args.pairs + 1):
                order = ("paru", "pura") if number % 2 else ("pura", "paru")
                pair = {"number": number, "order": list(order), "runs": {}, "ok": False}
                group["pairs"].append(pair)
                for helper in order:
                    run_label = f"{label}-pair-{number:02}"
                    with tempfile.TemporaryDirectory(prefix="run-", dir=scratch) as temp:
                        pair["runs"][helper] = trial(
                            setup, Path(temp) / "work", repos, database, fixture_paths, pins,
                            result_dir, run_label, helper, group["paru_conf"], server.requests, args.syu,
                        )
                    write_report(result_dir, report)
                pair["ok"] = all(run["ok"] for run in pair["runs"].values())
                if pair["ok"]:
                    group["completed_pairs"] += 1
                    pair["paru_over_pura"] = pair["runs"]["paru"]["elapsed_ns"] / pair["runs"]["pura"]["elapsed_ns"]
                write_report(result_dir, report)
                # Switch cohorts only after retaining both sides of a failed three-package pair.
                if not pair["ok"] and len(pins) == 3:
                    break
        finally:
            server.shutdown()
            thread.join()
    ratios = [pair["paru_over_pura"] for pair in group["pairs"] if pair["ok"]]
    if ratios:
        group["median_paru_over_pura"] = statistics.median(ratios)
    return group["completed_pairs"] == args.pairs


def benchmark(args, scratch, result_dir, report):
    if sys.platform != "linux" or os.getuid() == 0 or os.geteuid() == 0:
        raise BenchError("run the benchmark as a regular user on the CachyOS Linux host")
    missing = [name for name in TOOLS if not os.access(f"/usr/bin/{name}", os.X_OK)]
    if missing:
        raise BenchError(f"required existing system tools are missing: {', '.join(missing)}")
    if not args.pura.is_file() or not os.access(args.pura, os.X_OK):
        raise BenchError(f"Pura is not an executable file: {args.pura}")
    setup = scratch / "setup"
    report["binaries"] = setup_tools(setup, args.pura)
    preflight = scratch / "preflight"
    new_work(preflight)
    uid = checked(sandbox_command(setup, preflight, ["/usr/bin/id", "-u"])).strip()
    if uid != str(os.getuid()):
        raise BenchError(f"expected the sandbox to use unprivileged UID {os.getuid()}, got {uid!r}")
    fake_uid = checked(sandbox_command(setup, preflight, ["/usr/bin/fakeroot", "/usr/bin/id", "-u"])).strip()
    if fake_uid != "0":
        raise BenchError(f"fakeroot UID check failed: {fake_uid!r}")
    for which, info in report["binaries"].items():
        info["version"] = checked(sandbox_command(setup, preflight, [f"/tools/helper-{which}", "--version"])).strip()
    if not re.search(r"\bpura v2\.2\.1\b", report["binaries"]["pura"]["version"]):
        raise BenchError(f"expected Pura v2.2.1, got {report['binaries']['pura']['version']!r}")

    database = scratch / "pacman-snapshot"
    repos = snapshot_database(database)
    report["copied_sync_repos"] = repos
    arch = platform.machine()
    pins, fixture_paths = report["pins"], {}
    cache_base = Path.home() / ".cache" / "paru" / "clone"
    for entry in FIXTURES[:2] if args.two_only else FIXTURES:
        name = entry[0]
        try:
            first, second = pin_fixture(setup, scratch, cache_base / name, entry, arch)
            compare = checked(sandbox_command(setup, preflight,
                              ["/usr/bin/vercmp", first["version"], second["version"]])).strip()
            if compare not in ("-1", "1"):
                raise BenchError(f"{name}: pins must have distinct Arch versions, got {compare!r}")
            old, new = (first, second) if compare == "-1" else (second, first)
            bare = scratch / name / "pinned"
            checked(sandbox_command(setup, scratch / name,
                                    ["/usr/bin/git", "-C", "/work/pinned", "update-ref", "refs/heads/master", new["commit"]]))
            fixture_paths[name] = bare
            pins[name] = dict(old=old, new=new)
        except (BenchError, OSError, ValueError, subprocess.TimeoutExpired) as error:
            report["fixture_errors"][name] = str(error)
        write_report(result_dir, report)

    required = [entry[0] for entry in FIXTURES[:2]]
    if not all(name in pins for name in required):
        raise BenchError("the two required pinned Git histories could not be prepared")
    if len(pins) == 3:
        if run_cohort(args, setup, scratch, database, repos, fixture_paths, pins, result_dir, report):
            return True
        report["fallback"] = "A three-package pair failed. A fresh two-package cohort follows."
    elif not args.two_only:
        report["fallback"] = "The honk-core-bin fixture failed preparation. A two-package cohort follows."
    return run_cohort(args, setup, scratch, database, repos, fixture_paths,
                      {name: pins[name] for name in required}, result_dir, report)


def absolute_path(value):
    path = Path(value)
    if not path.is_absolute():
        raise argparse.ArgumentTypeError("expected an absolute path")
    return path


def positive_count(value):
    count = int(value)
    if count < 1:
        raise argparse.ArgumentTypeError("expected a positive number of pairs")
    return count


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog="The helpers use a disposable bwrap HOME and copied pacman database. "
        "Real makepkg downloads live sources and produces packages. Fakeroot pacman installs "
        "in a disposable root without scriptlets. Requires non-root bwrap with tmp-overlay support.",
    )
    parser.add_argument("--pura", required=True, type=absolute_path, help="absolute path to the Pura v2.2.1 binary")
    parser.add_argument("--pairs", default=4, type=positive_count, help="number of cold pairs per cohort (default: 4)")
    parser.add_argument("--output", required=True, type=absolute_path, help="directory for a new timestamped JSON/log run")
    parser.add_argument("--two-only", action="store_true", help="run only vicinae-bin and unisic-bin")
    parser.add_argument("--syu", action="store_true", help="use -Syu with a frozen local sync snapshot and AUR updates only")
    args = parser.parse_args(argv)
    args.output.mkdir(parents=True, exist_ok=True)
    result_dir = Path(tempfile.mkdtemp(prefix="bench-aur-" + time.strftime("%Y%m%d-%H%M%S", time.gmtime()) + "-", dir=args.output))
    report = {
        "schema_version": 1, "requested_pairs": args.pairs, "host": platform.node(), "arch": platform.machine(),
        "installation": "real makepkg and fakeroot pacman --noscriptlet under /work/root and /work/db",
        "isolation": "fresh bwrap HOME, copied pacman db, per-sandbox copy-on-write /usr dependencies, host networking for live sources",
        "cold_definition": "fresh Git clone, source, artifact, GnuPG and helper caches per trial; host kernel and remote caches are shared",
        "pins": {}, "fixture_errors": {}, "cohorts": [], "status": "running",
    }
    write_report(result_dir, report)
    print(f"Writing report to {result_dir / 'results.json'}", flush=True)
    try:
        with tempfile.TemporaryDirectory(prefix=".scratch-", dir=result_dir) as temp:
            ok = benchmark(args, Path(temp), result_dir, report)
        report["status"] = "completed" if ok else "failed"
    except (BenchError, OSError, ValueError, subprocess.TimeoutExpired) as error:
        report.update(status="failed", fatal_error=str(error))
        print(error, file=sys.stderr)
    except KeyboardInterrupt:
        report["status"] = "interrupted"
    finally:
        write_report(result_dir, report)
    return {"completed": 0, "interrupted": 130}.get(report["status"], 1)


if __name__ == "__main__":
    invocation = Path(sys.argv[0]).name
    if invocation in ("makepkg", "pacman", "sudo"):
        try:
            if invocation == "makepkg":
                sys.exit(instrumented_makepkg(sys.argv[1:]))
            args = sys.argv[1:]
            if invocation == "sudo":
                if args[:1] != ["/tools/pacman"]:
                    raise BenchError(f"isolated sudo accepts only /tools/pacman: {args!r}")
                args = args[1:]
            isolated_pacman(args)
        except (BenchError, OSError) as error:
            sys.exit(str(error))
    sys.exit(main())
