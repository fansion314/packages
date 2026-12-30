"""Benchmark cold core downloads and a clean firmware install on Arch Linux.

Each download round runs paru at 10, a comparison build and default pura, using
fresh package caches and a common core snapshot. The separately timed install
uses one empty root and local database per variant. The reported throughput is
package archive bytes divided by command wall time, including verification.
"""

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit


PACMAN = "/usr/bin/pacman"
PARU = "/usr/bin/paru"
PURA = "/tools/pura"
BWRAP = "/usr/bin/bwrap"
HOST_DB = Path("/var/lib/pacman")
CONFIG = "/work/pacman.conf"
INTEL = "linux-firmware-intel"
SMALL = tuple("""
    linux-firmware-radeon linux-firmware-cirrus linux-firmware-realtek
    linux-firmware-broadcom linux-firmware-whence acl attr bash bzip2 curl
    diffutils file findutils gawk grep gzip less nano sed tar which zstd zlib
    xz libarchive ncurses libcap expat gmp readline patch libffi libseccomp
    libusb systemd-libs tzdata libidn2 libnghttp2 libpsl ca-certificates-utils
""".split())
SCENARIOS = {
    "single": (INTEL,),
    "mixed": (INTEL, *SMALL),
    "multi": (INTEL, "linux-firmware-amdgpu", "linux-firmware-atheros", "linux-firmware-mediatek"),
    "small": SMALL,
    "cachyos": ("firefox",),
}
VARIANTS = {
    "paru-10": (PARU, 10),
    "paru-32": (PARU, 32),
    "pura": (PURA, 10),
}
ARCHIVE = re.compile(r"[^/]+\.pkg\.tar(?:\.(?:zst|xz|gz|bz2|lrz|lzo|lz4|lz|Z))?\Z")
SHA256 = re.compile(r"[0-9a-fA-F]{64}\Z")
PURA_TRACE = re.compile(r"^pura: peak_slots=(\d+) range_requests=(\d+) limit=(\d+) per_package=(\d+)\b")
PURA_DEFAULTS = {"pura": (10, 4), "pura-previous": (32, 16)}
MIB = 1024**2
SETUP_TIMEOUT = 300
SAMPLE_TIMEOUT = 1200
DB_MAX_AGE = 24 * 60 * 60


def file_digest(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for data in iter(lambda: stream.read(MIB), b""):
            digest.update(data)
    return digest.hexdigest()


def write_report(output, report):
    temporary = output / ".summary.json.tmp"
    temporary.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    temporary.replace(output / "summary.json")


def rotated_variants(variants, offset):
    variants = tuple(variants)
    offset %= len(variants)
    return variants[offset:] + variants[:offset]


def schedule(scenarios, pairs, variants=VARIANTS):
    for pair in range(1, pairs + 1):
        for index, scenario in enumerate(scenarios):
            for variant in rotated_variants(variants, pair - 1 + index):
                yield pair, scenario, variant
    for variant in rotated_variants(variants, pairs + len(scenarios) - 1):
        yield 1, "install", variant


def pacman_config(server, parallel):
    return f"""[options]
Architecture = auto
RootDir = /work/root
DBPath = /work/db
CacheDir = /work/packages
LogFile = /work/pacman.log
GPGDir = /work/trust
HookDir = /work/hooks
SigLevel = Required DatabaseOptional TrustedOnly
ParallelDownloads = {parallel}

[core]
Server = {server}
"""


def sandbox(work, pura, command, local_db=None, trace=False):
    argv = [
        BWRAP, "--unshare-user", "--uid", "0", "--gid", "0", "--unshare-pid",
        "--unshare-ipc", "--unshare-uts", "--die-with-parent", "--new-session",
        "--clearenv", "--cap-drop", "ALL", "--ro-bind", "/usr", "/usr",
        "--symlink", "usr/bin", "/bin", "--symlink", "usr/bin", "/sbin",
        "--symlink", "usr/lib", "/lib", "--symlink", "usr/lib", "/lib64",
        "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp", "--tmpfs", "/run",
        "--dir", "/var", "--dir", "/etc", "--symlink", "/proc/self/mounts", "/etc/mtab",
        "--symlink", CONFIG, "/etc/pacman.conf", "--bind", str(work), "/work",
        "--ro-bind", str(pura), PURA, "--chdir", "/work",
    ]
    if local_db is not None:
        argv += ["--ro-bind", str(local_db), "/work/db/local"]
    for dest in (
        "/etc/passwd", "/etc/group", "/etc/hosts", "/etc/resolv.conf", "/etc/nsswitch.conf",
        "/etc/ld.so.cache", "/etc/localtime", "/etc/makepkg.conf", "/etc/ssl/certs",
        "/etc/ssl/cert.pem", "/etc/ssl/openssl.cnf", "/etc/ca-certificates/extracted",
    ):
        path = Path(dest)
        if path.exists():
            argv += ["--ro-bind", str(path.resolve()), dest]
    for key, value in {
        "LC_ALL": "C", "PATH": "/usr/bin", "HOME": "/work/home", "TMPDIR": "/tmp",
        "XDG_CACHE_HOME": "/work/home/.cache", "XDG_STATE_HOME": "/work/home/.local/state",
        "XDG_CONFIG_HOME": "/work/home/.config", "XDG_DATA_HOME": "/work/home/.local/share",
        "PARU_CONF": "/work/paru.conf",
    }.items():
        argv += ["--setenv", key, value]
    if trace:
        argv += ["--setenv", "PURA_TRACE", "1"]
    for cap in ("CHOWN", "DAC_OVERRIDE", "FOWNER", "FSETID", "SETUID", "SETGID", "SYS_CHROOT"):
        argv += ["--cap-add", f"CAP_{cap}"]
    return [*argv, "--", *command]


def make_work(work, config, seed=None):
    for folder in ("root", "db/sync", "db/local", "packages", "hooks", "home"):
        (work / folder).mkdir(parents=True)
    (work / "pacman.conf").write_text(config)
    (work / "paru.conf").write_text("[options]\n")
    if seed is None:
        (work / "trust").mkdir(mode=0o700)
        return
    for path in (seed / "db/sync").glob("*.db*"):
        shutil.copy2(path, work / "db/sync")
    shutil.copytree(
        seed / "trust", work / "trust", symlinks=True,
        ignore=shutil.ignore_patterns("S.*", "*.lock", ".#lk*"),
    )


def capture(argv, log, timeout=SETUP_TIMEOUT):
    with log.open("ab") as stderr:
        result = subprocess.run(
            argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=stderr,
            text=True, encoding="utf-8", errors="replace", timeout=timeout,
        )
        if result.returncode:
            stderr.write(result.stdout.encode())
            raise RuntimeError(f"exit {result.returncode} from {argv[0]}; see {log.name}")
    return result.stdout


def first_server(log, repo):
    servers = capture(["/usr/bin/pacman-conf", "-r", repo, "Server"], log).splitlines()
    server = next((line.strip() for line in servers if line.strip()), "")
    url = urlsplit(server)
    if url.scheme not in ("http", "https") or not url.hostname or any(c.isspace() for c in server):
        raise ValueError(f"the first configured {repo} Server must be an HTTP(S) URL")
    return server


def prepare(seed, installed, pura, config, log):
    if (HOST_DB / "db.lck").exists():
        raise ValueError("host pacman database is locked")
    make_work(seed, config)
    shutil.copytree(HOST_DB / "local", installed, symlinks=True)
    source = HOST_DB / "sync/core.db"
    snapshot = seed / "db/sync/core.db"
    source_digest = None
    if source.is_file() and source.stat().st_size:
        shutil.copy2(source, snapshot)
        source_digest = file_digest(snapshot)
        signature = source.with_suffix(".db.sig")
        if signature.is_file():
            shutil.copy2(signature, snapshot.parent)
    if (HOST_DB / "db.lck").exists():
        raise ValueError("host pacman database changed during setup")

    refresh = "-Sy"
    if not snapshot.exists() or time.time() - snapshot.stat().st_mtime > DB_MAX_AGE:
        refresh = "-Syy"
    for command in (
        ["/usr/bin/pacman-key", "--gpgdir", "/work/trust", "--init"],
        ["/usr/bin/pacman-key", "--gpgdir", "/work/trust", "--populate", "archlinux",
         *(["cachyos"] if "[cachyos-extra-v3]" in config else [])],
        [PACMAN, "--config", CONFIG, "--noconfirm", refresh],
    ):
        with log.open("a") as stream:
            print(*command, file=stream)
        stdout = capture(sandbox(seed, pura, command), log)
        with log.open("a") as stream:
            stream.write(stdout)
    if not snapshot.is_file() or not snapshot.stat().st_size:
        raise ValueError("empty private core database after refresh")
    return {"sha256": file_digest(snapshot), "host_sha256": source_digest, "refresh": refresh}


def package_plan(output, targets, allow_dependencies):
    expected = {}
    for line in output.splitlines():
        if not line.startswith("bench-repo\t"):
            continue
        _, name, version, filename, digest = line.split("\t")
        if name in expected or not ARCHIVE.fullmatch(filename) or not SHA256.fullmatch(digest):
            raise ValueError(f"invalid package plan entry {line!r}")
        expected[name] = {"version": version, "filename": filename, "sha256": digest.lower()}
    targets = set(targets)
    missing = sorted(targets - expected.keys())
    extra = sorted(expected.keys() - targets) if not allow_dependencies else []
    if missing or extra:
        raise ValueError(f"unexpected pacman plan, missing targets {missing}, extra dependencies {extra}")
    return expected


def plan(seed, installed, pura, targets, install, log):
    command = [PACMAN, "--config", CONFIG, "--noconfirm", "-Sp",
               "--print-format", "bench-repo\t%n\t%v\t%f\t%h", *targets]
    stdout = capture(sandbox(seed, pura, command, None if install else installed), log)
    with log.open("a") as stream:
        stream.write(stdout)
    return package_plan(stdout, (target.split("/", 1)[1] for target in targets), install)


def archives(cache):
    found = {}
    for path in sorted(cache.iterdir()):
        if ARCHIVE.fullmatch(path.name) and path.is_file() and not path.is_symlink():
            found[path.name] = {"bytes": path.stat().st_size, "sha256": file_digest(path)}
    return found


def check_archives(found, expected):
    hashes = {entry["filename"]: entry["sha256"] for entry in expected.values()}
    missing = sorted(hashes.keys() - found.keys())
    extra = sorted(found.keys() - hashes.keys())
    mismatched = sorted(name for name in found.keys() & hashes.keys()
                        if found[name]["sha256"] != hashes[name])
    return {"missing": missing, "extra": extra, "sha256_mismatches": mismatched}


def read_pura_trace(path):
    traces, fallback, native_small = [], None, None
    with path.open(errors="replace") as stderr:
        for line in stderr:
            if "pura: using native pacman downloads" in line or "pura: native retry" in line:
                fallback = line.strip()
            if line.startswith("pura: native small packages parallel="):
                native_small = int(line.split("=")[-1])
            match = PURA_TRACE.match(line)
            if match:
                fields = ("peak_slots", "range_requests", "limit", "per_package")
                traces.append(dict(zip(fields, map(int, match.groups()))))
    return traces, fallback, native_small


def measure(sample, work, seed, installed, pura, config, expected, output, variants=VARIANTS):
    scenario, variant, label = (sample[key] for key in ("scenario", "variant", "label"))
    install = scenario == "install"
    binary, parallel = variants[variant]
    make_work(work, config, seed)
    command = [binary, "--repo", "--sudo", "/usr/bin/env", "--config", CONFIG,
               "--root", "/work/root", "--noconfirm", "-S" if install else "-Sw", *sample["targets"]]
    sample["command"] = command
    argv = sandbox(work, pura, command, None if install else installed, trace=binary == PURA)
    stdout_name, stderr_name = f"{label}.stdout.log", f"{label}.stderr.log"
    sample["logs"] = {"stdout": stdout_name, "stderr": stderr_name}
    failure = None
    with (output / stdout_name).open("wb") as stdout, (output / stderr_name).open("wb") as stderr:
        start = time.monotonic()
        try:
            result = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr,
                                    timeout=SAMPLE_TIMEOUT)
            sample["returncode"] = result.returncode
            if result.returncode:
                failure = f"transaction exited with {result.returncode}"
        except (OSError, subprocess.TimeoutExpired) as error:
            failure = str(error) if isinstance(error, OSError) else f"transaction exceeded {SAMPLE_TIMEOUT}s"
        finally:
            sample["seconds"] = time.monotonic() - start

    if (work / "pacman.log").is_file():
        transaction_name = f"{label}.pacman.log"
        shutil.copyfile(work / "pacman.log", output / transaction_name)
        sample["logs"]["pacman"] = transaction_name
    sample["archives"] = found = archives(work / "packages")
    sample["archive_check"] = check = check_archives(found, expected)
    sample["partial_files"] = sorted(path.name for path in (work / "packages").glob("*.part*"))
    sample["archive_bytes"] = sum(artifact["bytes"] for artifact in found.values())
    if binary == PURA:
        sample["pura_trace"], sample["pura_native_fallback"], sample["native_small_limit"] = read_pura_trace(output / stderr_name)
    if failure:
        raise RuntimeError(failure)
    if sample.get("pura_native_fallback"):
        raise ValueError(sample["pura_native_fallback"])
    if binary == PURA and scenario == "small":
        if sample["native_small_limit"] != parallel or sample["pura_trace"]:
            raise ValueError("expected a native small-only transaction")
    elif binary == PURA and not any(
        0 < trace["peak_slots"] <= trace["limit"]
        and (trace["limit"], trace["per_package"]) == PURA_DEFAULTS[variant]
        for trace in sample["pura_trace"]
    ):
        raise ValueError("pura trace did not confirm downloader activity with the default limits")
    if any(check.values()) or sample["partial_files"]:
        raise ValueError("cache archives differ from the frozen core package plan")
    if install:
        query = [PACMAN, "--config", CONFIG]
        log = output / f"{label}.verify.log"
        sample["logs"]["verify"] = log.name
        installed_versions = dict(line.split(maxsplit=1) for line in
                                  capture(sandbox(work, pura, [*query, "-Q"]), log).splitlines())
        sample["installed_versions"] = installed_versions
        if installed_versions != {name: entry["version"] for name, entry in expected.items()}:
            raise ValueError("installed versions differ from the frozen core package plan")
        if not any((work / "root").iterdir()):
            raise ValueError("install left the initially empty root unchanged")
        stdout = capture(sandbox(work, pura, [*query, "-Qk"]), log)
        with log.open("a") as stream:
            stream.write(stdout)
    elif any((work / "root").iterdir()):
        raise ValueError("download wrote to the initially empty install root")
    sample["mib_per_second"] = sample["archive_bytes"] / MIB / sample["seconds"]


def summarize(samples, variants=VARIANTS):
    summary = {}
    for scenario in dict.fromkeys(sample["scenario"] for sample in samples):
        group = [sample for sample in samples if sample["scenario"] == scenario]
        verified = [sample for sample in group if sample["status"] == "ok"]
        complete_pairs = [pair for pair in sorted({sample["pair"] for sample in group})
                          if sum(sample["pair"] == pair for sample in verified) == len(variants)]
        fingerprints = {tuple(sorted((name, entry["sha256"]) for name, entry in sample["archives"].items()))
                        for sample in verified}
        medians = {}
        for variant in variants:
            good = [sample for sample in verified if sample["variant"] == variant]
            matched = [sample for sample in good if sample["pair"] in complete_pairs]
            medians[variant] = {
                "verified": len(good), "scheduled": sum(sample["variant"] == variant for sample in group),
                "all_verified": median_metrics(good), "complete_pairs": median_metrics(matched),
            }
        summary[scenario] = {"complete_pairs": complete_pairs, "medians": medians,
                             "archive_sets_match": len(verified) == len(group) and len(fingerprints) == 1}
    return summary


def median_metrics(samples):
    if not samples:
        return None
    return {field: statistics.median(sample[field] for sample in samples)
            for field in ("seconds", "mib_per_second")}


def benchmark(args):
    if sys.platform != "linux" or os.geteuid() == 0:
        raise ValueError("run as an unprivileged user on Arch Linux")
    pura = args.pura.resolve(strict=True)
    for binary in (pura, Path(PARU), Path(PACMAN), Path(BWRAP)):
        if not binary.is_file() or not os.access(binary, os.X_OK):
            raise ValueError(f"executable missing: {binary}")
    if pura.samefile(PARU):
        raise ValueError("pura and /usr/bin/paru must be distinct executables")
    variants = VARIANTS
    builds = {"pura": pura}
    if args.previous_pura:
        previous = args.previous_pura.resolve(strict=True)
        if not previous.is_file() or not os.access(previous, os.X_OK) or file_digest(previous) == file_digest(pura):
            raise ValueError("expected a distinct executable for --previous-pura")
        builds["pura-previous"] = previous
        variants = {"paru-10": (PARU, 10), "pura-previous": (PURA, 10), "pura": (PURA, 10)}

    output = args.output
    output.mkdir(parents=True, exist_ok=True)
    if any(output.iterdir()):
        raise ValueError(f"output directory must be empty: {output}")
    print(f"Report directory {output}", flush=True)

    scenarios = {name: SCENARIOS[name] for name in args.scenarios}
    scenarios["install"] = SCENARIOS["single"]
    targets = {name: [("cachyos-extra-v3/" if name == "cachyos" else "core/") + pkg
                      for pkg in packages] for name, packages in scenarios.items()}
    samples = [dict(pair=pair, scenario=name, variant=variant, status="pending",
                    label=f"{pair:02}-{name}-{variant}", targets=targets[name])
               for pair, name, variant in schedule(args.scenarios, args.pairs, variants)]
    report = dict(kernel=platform.release(), machine=platform.machine(), pairs=args.pairs,
                  scenarios=scenarios, samples=samples, plans={}, plan_errors={})
    write_report(output, report)
    try:
        log = output / "setup.log"
        report["core_server"] = server = first_server(log, "core")
        configs = {parallel: pacman_config(server, parallel) for _, parallel in variants.values()}
        if "cachyos" in scenarios:
            report["cachyos_server"] = cachyos = first_server(log, "cachyos-extra-v3")
            for parallel in configs:
                configs[parallel] += f"\n[cachyos-extra-v3]\nServer = {cachyos}\n"
        for parallel, config in configs.items():
            (output / f"pacman-{parallel}.conf").write_text(config)
        with tempfile.TemporaryDirectory(prefix="pura-bench-", dir="/var/tmp") as directory:
            base = Path(directory)
            seed, installed = base / "seed", base / "installed"
            report["core_db"] = prepare(seed, installed, pura, configs[10], log)
            if "cachyos" in scenarios:
                report["cachyos_db_sha256"] = file_digest(seed / "db/sync/cachyos-extra-v3.db")
            report["binaries"] = {}
            for name, path in {"pacman": Path(PACMAN), "paru": Path(PARU), **builds}.items():
                command = PURA if name in builds else str(path)
                argv = sandbox(seed, builds.get(name, pura), [command, "--version"])
                report["binaries"][name] = {"sha256": file_digest(path), "version": capture(argv, log).strip()}
            report["variants"] = {
                variant: {"input_parallel_downloads": parallel}
                for variant, (_, parallel) in variants.items()
            }
            for variant in builds:
                total, single = PURA_DEFAULTS[variant]
                report["variants"][variant].update(default_max=total, default_single=single, trace=True)
            for name in scenarios:
                try:
                    report["plans"][name] = plan(seed, installed, pura,
                                                targets[name],
                                                name == "install", output / f"{name}.plan.log")
                except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as error:
                    report["plan_errors"][name] = str(error)

            for sample in samples:
                print(sample["label"], flush=True)
                name = sample["scenario"]
                if name in report["plan_errors"]:
                    sample.update(status="blocked", error=report["plan_errors"][name])
                else:
                    parallel = variants[sample["variant"]][1]
                    executable = builds.get(sample["variant"], pura)
                    try:
                        with tempfile.TemporaryDirectory(dir=base) as trial:
                            measure(sample, Path(trial), seed, installed, executable, configs[parallel],
                                    report["plans"][name], output, variants)
                    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as error:
                        sample.update(status="failed", error=str(error))
                    else:
                        sample["status"] = "ok"
                write_report(output, report)
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired, KeyboardInterrupt) as error:
        report["error"] = str(error) or "interrupted"
        for sample in samples:
            if sample["status"] == "pending":
                sample.update(status="blocked", error=report["error"])
    finally:
        report["summary"] = summarize(samples, variants)
        write_report(output, report)
    return all(group["archive_sets_match"] for group in report["summary"].values()) and "error" not in report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pura", type=Path, required=True, help="absolute path to the pura executable")
    parser.add_argument("--previous-pura", type=Path, help="compare the previous 32/16 build instead of paru at 32")
    parser.add_argument("--pairs", type=int, default=4, help="number of rounds for the download scenarios")
    parser.add_argument("--scenarios", nargs="+", choices=SCENARIOS,
                        default=["single", "mixed", "multi", "small"])
    parser.add_argument("--output", type=Path, required=True, help="absolute path to a new or empty report directory")
    args = parser.parse_args()
    if not args.pura.is_absolute() or not args.output.is_absolute():
        parser.error("--pura and --output require absolute paths")
    if args.pairs < 1:
        parser.error("--pairs must be positive")
    if len(set(args.scenarios)) != len(args.scenarios):
        parser.error("--scenarios cannot contain duplicates")
    try:
        if not benchmark(args):
            parser.exit(1, f"Benchmark incomplete or failed. See {args.output / 'summary.json'}.\n")
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
