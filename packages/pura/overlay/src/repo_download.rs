//! One transaction-local CacheServer. libalpm still owns selection, confirmation,
//! the package cache, signature checks, retries and installation.
use crate::{args::Args, config::Config};
use anyhow::{Context, Result, bail, ensure};
use hyper::header::{
    ACCEPT_ENCODING, ACCEPT_RANGES, CONTENT_ENCODING, CONTENT_LENGTH, CONTENT_RANGE, RANGE,
};
use hyper::{Body, Method, Request, Response, StatusCode, server::conn::Http, service::service_fn};
use reqwest::{Client, Url, redirect};
use std::convert::Infallible;
use std::io::{Read, Write};
use std::path::Path;
use std::sync::Arc;
use std::sync::atomic::AtomicU64;
use std::time::Duration;
use tempfile::NamedTempFile;
use tokio::net::TcpListener;
use tokio::task::{JoinHandle, JoinSet};
use tokio::time::timeout;

#[cfg(test)]
mod tests;
mod transfer;
use transfer::{Budget, Transfer};

const MIB: u64 = 1024 * 1024;
const TIMEOUT: Duration = Duration::from_secs(20);

#[derive(Clone, Copy, Debug, PartialEq)]
struct Limits {
    total: usize,
    per_file: usize,
    threshold: u64,
}

impl Default for Limits {
    fn default() -> Self {
        Self {
            total: 10,
            per_file: 4,
            threshold: 16 * MIB,
        }
    }
}

impl Limits {
    fn read() -> Result<Self> {
        let path = dirs::config_dir()
            .context("missing config directory")?
            .join("pura/pura.conf");
        match std::fs::read_to_string(&path) {
            Ok(text) => Self::parse(&text).with_context(|| path.display().to_string()),
            Err(err) if err.kind() == std::io::ErrorKind::NotFound => Ok(Self::default()),
            Err(err) => Err(err).with_context(|| path.display().to_string()),
        }
    }

    fn parse(text: &str) -> Result<Self> {
        let mut limits = Self::default();
        for (index, line) in text.lines().enumerate() {
            let line = line.split('#').next().unwrap().trim();
            if line.is_empty() || line == "[options]" {
                continue;
            }
            let (key, value) = line
                .split_once('=')
                .with_context(|| format!("expected key = value on line {}", index + 1))?;
            let key = key.trim();
            let number = value
                .trim()
                .parse::<u64>()
                .with_context(|| format!("invalid {key}"))?;
            match key {
                "MaxDownloads" | "MaxSegmentsPerPackage" => {
                    ensure!(
                        (1..=1024).contains(&number),
                        "{key} must be between 1 and 1024"
                    );
                    if key == "MaxDownloads" {
                        limits.total = number as usize;
                    } else {
                        limits.per_file = number as usize;
                    }
                }
                "SplitThresholdMiB" => {
                    limits.threshold = number
                        .checked_mul(MIB)
                        .context("SplitThresholdMiB is too large")?
                }
                _ => bail!("unknown option {key}"),
            }
        }
        limits.per_file = limits.per_file.min(limits.total);
        Ok(limits)
    }
}

pub(crate) struct Relay {
    file: NamedTempFile,
    task: JoinHandle<()>,
    budget: Arc<Budget>,
}

impl Drop for Relay {
    fn drop(&mut self) {
        self.task.abort();
        self.budget.report();
    }
}

impl Relay {
    pub fn config_path(&self) -> Result<&str> {
        self.file
            .path()
            .to_str()
            .context("invalid temporary config path")
    }

    pub fn for_transaction(config: &Config, args: &Args<&str>) -> Result<Option<Self>> {
        if args.op != "sync"
            || !matches!(args.bin, "pacman" | "/usr/bin/pacman")
            || (args.targets.is_empty() && !args.has_arg("u", "sysupgrade"))
            || args.args.iter().any(|arg| {
                matches!(
                    arg.key,
                    "p" | "print"
                        | "print-format"
                        | "i"
                        | "info"
                        | "s"
                        | "search"
                        | "l"
                        | "list"
                        | "g"
                        | "groups"
                        | "c"
                        | "clean"
                        | "sysroot"
                        | "arch"
                )
            })
            || !config.pacman.xfer_command.is_empty()
            || config.pacman_conf_bin.is_some()
        {
            return Ok(None);
        }
        let limits = Limits::read()?;
        if config.pacman.parallel_downloads <= limits.total as u64
            && small_targets_only(config, args, limits.threshold)
        {
            if std::env::var("PURA_TRACE").as_deref() == Ok("1") {
                eprintln!(
                    "pura: native small packages parallel={}",
                    config.pacman.parallel_downloads
                );
            }
            return Ok(None);
        }
        match Self::start(config, limits) {
            Ok(relay) => Ok(relay),
            Err(error) => {
                eprintln!("pura: using native pacman downloads ({error:#})");
                Ok(None)
            }
        }
    }

    fn start(config: &Config, limits: Limits) -> Result<Option<Self>> {
        let expand = |path: Option<&Path>| {
            pacmanconf::Config::expand_with_opts(
                Some(Path::new("/usr/bin/pacman-conf")),
                path,
                config.root.as_deref().map(Path::new),
            )
        };
        let original = expand(config.pacman_conf.as_deref().map(Path::new))?;
        let listener = std::net::TcpListener::bind(("127.0.0.1", 0))?;
        listener.set_nonblocking(true)?;
        let mut random = [0u8; 16];
        std::fs::File::open("/dev/urandom")?.read_exact(&mut random)?;
        let prefix = format!("/{:032x}/", u128::from_ne_bytes(random));
        let address = format!("http://{}{prefix}", listener.local_addr()?);
        let Some((text, servers)) = overlay(&original, &address, limits.total) else {
            return Ok(None);
        };
        let mut file = NamedTempFile::new()?;
        file.write_all(text.as_bytes())?;
        // pacman-conf strips trailing slashes from explicitly set DBPath/GPGDir.
        let parsed = expand(Some(file.path()))?;
        let normalized = |s: &str| {
            s.lines()
                .map(|line| {
                    if line.starts_with("DBPath = ") || line.starts_with("GPGDir = ") {
                        line.trim_end_matches('/')
                    } else {
                        line
                    }
                })
                .collect::<Vec<_>>()
                .join("\n")
        };
        ensure!(
            normalized(&text) == normalized(&parsed),
            "configuration did not round-trip"
        );
        let budget = Arc::new(Budget::new(limits));
        let service = Arc::new(Service {
            prefix,
            received: servers
                .iter()
                .map(|_| Arc::new(AtomicU64::new(0)))
                .collect(),
            servers,
            client: client()?,
            budget: budget.clone(),
        });
        let listener = TcpListener::from_std(listener)?;
        let task = tokio::spawn(service.serve(listener));
        Ok(Some(Self { file, task, budget }))
    }
}

// Use the already-open database solely to rule out splitting. Never preview
// a transaction or pick a provider on pacman's behalf. A refresh, upgrade or
// unresolved dependency can introduce a large archive, so keep the relay.
fn small_targets_only(config: &Config, args: &Args<&str>, threshold: u64) -> bool {
    if args.has_arg("y", "refresh") || args.has_arg("u", "sysupgrade") || args.targets.is_empty() {
        return false;
    }
    let dbs = config.alpm.syncdbs();
    args.targets.iter().all(|target| {
        let (repo, name) = target
            .split_once('/')
            .map_or((None, *target), |(r, n)| (Some(r), n));
        let package = dbs
            .iter()
            .filter(|db| match repo {
                Some(repo) => repo == db.name(),
                None => db.usage().is_ok_and(|u| u.contains(alpm::Usage::INSTALL)),
            })
            .find_map(|db| db.pkg(name).ok());
        package.is_some_and(|pkg| {
            pkg.size() > 0
                && pkg.size() as u64 <= threshold
                && pkg.depends().iter().all(|dep| {
                    config
                        .alpm
                        .localdb()
                        .pkgs()
                        .find_satisfier(dep.to_string())
                        .is_some()
                })
        })
    })
}

// Only substitute an additional cache server. Never rewrite the configured
// mirrors or contact a second one. Unsupported transactions stay entirely native.
fn overlay(input: &str, address: &str, total: usize) -> Option<(String, Vec<Url>)> {
    let mut result = String::new();
    let mut servers = Vec::new();
    let mut need_server = false;
    let mut parallel = false;
    for line in input.lines() {
        if line.starts_with('[') {
            if need_server {
                return None;
            }
            need_server = line != "[options]";
        }
        if line.starts_with("XferCommand = ") || line.starts_with("CacheServer = ") {
            return None;
        }
        if line.starts_with("ParallelDownloads = ") {
            result.push_str(&format!("ParallelDownloads = {total}\n"));
            parallel = true;
            continue;
        }
        if need_server && let Some(server) = line.strip_prefix("Server = ") {
            let url = Url::parse(server).ok()?;
            if !matches!(url.scheme(), "http" | "https")
                || !url.has_host()
                || !url.username().is_empty()
                || url.password().is_some()
                || url.query().is_some()
                || url.fragment().is_some()
            {
                return None;
            }
            result.push_str(&format!("CacheServer = {address}{}\n", servers.len()));
            servers.push(url);
            need_server = false;
        }
        result.push_str(line);
        result.push('\n');
    }
    (parallel && !need_server && !servers.is_empty()).then_some((result, servers))
}

// A configured HTTPS mirror may hand off to a release CDN. Never copy
// credentials, downgrade TLS, or follow cross-origin literal IP/local names.
fn redirect_allowed(from: &Url, to: &Url) -> bool {
    if !to.username().is_empty() || to.password().is_some() {
        return false;
    }
    if from.origin() == to.origin() {
        return true;
    }
    from.scheme() == "https"
        && to.scheme() == "https"
        && to.port_or_known_default() == Some(443)
        && to.domain().is_some_and(|domain| {
            let name = domain.trim_end_matches('.');
            name.contains('.')
                && ![".localhost", ".local", ".internal", ".lan", ".home.arpa"]
                    .iter()
                    .any(|suffix| name.ends_with(suffix))
        })
}

fn client() -> Result<Client> {
    Ok(Client::builder()
        .user_agent(concat!("pura/", env!("CARGO_PKG_VERSION")))
        .http1_only()
        .no_gzip()
        .no_brotli()
        .no_deflate()
        .connect_timeout(Duration::from_secs(10))
        .referer(false)
        .redirect(redirect::Policy::none())
        .build()?)
}

struct Service {
    prefix: String,
    servers: Vec<Url>,
    received: Vec<Arc<AtomicU64>>,
    client: Client,
    budget: Arc<Budget>,
}

impl Service {
    async fn serve(self: Arc<Self>, listener: TcpListener) {
        let mut connections = JoinSet::new();
        loop {
            tokio::select! {
                accepted = listener.accept() => {
                    let Ok((socket, _)) = accepted else { break };
                    let _ = socket.set_nodelay(true);
                    let service = self.clone();
                    connections.spawn(async move {
                        let handler = service_fn(move |req| service.clone().handle(req));
                        let _ = Http::new().http1_only(true).serve_connection(socket, handler).await;
                    });
                }
                _ = connections.join_next(), if !connections.is_empty() => (),
            }
        }
    }

    // The caller can supply only a single package filename in a known repo.
    // No URL, path traversal, credentials or request headers are proxied.
    fn target(&self, req: &Request<Body>) -> Option<(usize, Url)> {
        let uri = req.uri();
        if req.method() != Method::GET || uri.authority().is_some() || uri.query().is_some() {
            return None;
        }
        let (repo, file) = uri.path().strip_prefix(&self.prefix)?.split_once('/')?;
        if !file.contains(".pkg.tar")
            || !file
                .bytes()
                .all(|c| c.is_ascii_alphanumeric() || b".-_+@".contains(&c))
        {
            return None;
        }
        let repo = repo.parse::<usize>().ok()?;
        let mut url = self.servers.get(repo)?.clone();
        url.path_segments_mut().ok()?.pop_if_empty().push(file);
        Some((repo, url))
    }

    async fn handle(self: Arc<Self>, req: Request<Body>) -> Result<Response<Body>, Infallible> {
        let missing = || {
            Response::builder()
                .status(StatusCode::NOT_FOUND)
                .body(Body::empty())
                .unwrap()
        };
        let Some((repo, url)) = self.target(&req) else {
            return Ok(missing());
        };
        match self.fetch(&req, repo, url).await {
            Ok(response) => Ok(response),
            Err(err) => {
                if self.budget.trace {
                    eprintln!("pura: native retry ({err})");
                }
                log::debug!("cache miss: {err:#}");
                self.budget.fallback().await;
                Ok(missing())
            }
        }
    }

    async fn fetch(&self, req: &Request<Body>, repo: usize, url: Url) -> Result<Response<Body>> {
        let slot = self.budget.primary().await?;
        let resume = req.headers().get(RANGE);
        let offset = if let Some(range) = resume {
            range
                .to_str()?
                .strip_prefix("bytes=")
                .and_then(|s| s.strip_suffix('-'))
                .filter(|s| s.bytes().all(|b| b.is_ascii_digit()))
                .context("invalid resume request")?
                .parse::<u64>()?
        } else {
            0
        };
        // Resolve redirects once. All ranges go to this exact final URL,
        // including its query string. Never log temporary signed URLs.
        let mut endpoint = url.clone();
        let mut redirects = 0;
        let reply = loop {
            let mut get = self
                .client
                .get(endpoint.clone())
                .header(ACCEPT_ENCODING, "identity");
            if let Some(range) = resume {
                get = get.header(RANGE, range);
            }
            let reply = timeout(TIMEOUT, get.send())
                .await?
                .map_err(reqwest::Error::without_url)?;
            if !matches!(reply.status().as_u16(), 301 | 302 | 303 | 307 | 308) {
                break reply;
            }
            let location = reply
                .headers()
                .get(hyper::header::LOCATION)
                .context("missing redirect location")?;
            let next = endpoint.join(location.to_str()?)?;
            ensure!(
                redirects < 5 && redirect_allowed(&endpoint, &next),
                "unsupported mirror redirect"
            );
            endpoint = next;
            redirects += 1;
        };
        ensure!(identity(&reply), "encoded response");
        let mut headers = Response::builder().status(reply.status());
        let size = reply.content_length();
        let total = size
            .map(|len| offset.checked_add(len).context("invalid length"))
            .transpose()?;
        let ranges = if resume.is_some() {
            let end = total.context("missing length")?;
            check_range(&reply, offset, end, end)?;
            headers = headers.header(CONTENT_RANGE, &reply.headers()[CONTENT_RANGE]);
            // A valid 206 is itself evidence, even without Accept-Ranges.
            true
        } else {
            ensure!(
                reply.status() == StatusCode::OK && !reply.headers().contains_key(CONTENT_RANGE),
                "expected full response, got {}",
                reply.status()
            );
            reply
                .headers()
                .get(ACCEPT_RANGES)
                .is_some_and(|v| v == "bytes")
        };
        let split = !url.path().ends_with(".sig")
            && ranges
            && size.is_some_and(|s| s > self.budget.limits.threshold);
        let filename = url.path().rsplit('/').next().unwrap_or_default();
        if self.budget.trace && !url.path().ends_with(".sig") {
            eprintln!(
                "pura: archive={filename} origin={} redirects={redirects} endpoint={} offset={offset} length={size:?} split_eligible={split}",
                url.host_str().unwrap_or_default(),
                endpoint.host_str().unwrap_or_default()
            );
        }
        if let Some(size) = size {
            headers = headers.header(CONTENT_LENGTH, size);
        }
        let transfer = Transfer::new(
            self,
            repo,
            slot,
            reply,
            filename,
            offset..total.unwrap_or(u64::MAX),
            split,
        );
        Ok(headers.body(Body::wrap_stream(futures::stream::try_unfold(
            transfer,
            |mut t| async move {
                match t.next().await {
                    Ok(chunk) => Ok::<_, anyhow::Error>(chunk.map(|bytes| (bytes, t))),
                    Err(err) => {
                        t.cancel().await;
                        Err(err)
                    }
                }
            },
        )))?)
    }
}

fn identity(reply: &reqwest::Response) -> bool {
    reply
        .headers()
        .get_all(CONTENT_ENCODING)
        .iter()
        .all(|v| v == "identity")
}

fn check_range(reply: &reqwest::Response, start: u64, end: u64, total: u64) -> Result<()> {
    let mut ranges = reply.headers().get_all(CONTENT_RANGE).iter();
    ensure!(
        start < end
            && end <= total
            && reply.status() == StatusCode::PARTIAL_CONTENT
            && identity(reply)
            && reply.content_length() == Some(end - start)
            && ranges
                .next()
                .is_some_and(|v| v == format!("bytes {start}-{}/{total}", end - 1).as_str())
            && ranges.next().is_none(),
        "invalid partial response, HTTP {}",
        reply.status()
    );
    Ok(())
}
