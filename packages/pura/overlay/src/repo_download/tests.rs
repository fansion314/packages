use super::*;
use hyper::body::Bytes;
use hyper::service::make_service_fn;
use std::sync::atomic::{AtomicUsize, Ordering::SeqCst};
use tokio::time::sleep;

#[test]
fn config_defaults_bounds_and_threshold() {
    assert_eq!(
        Limits::parse("").unwrap(),
        Limits {
            total: 10,
            per_file: 4,
            threshold: 16 * MIB
        }
    );
    let old = Limits::parse("MaxDownloads = 32\nMaxSegmentsPerPackage = 16").unwrap();
    assert_eq!((old.total, old.per_file), (32, 16));
    assert_eq!(
        Limits::parse(include_str!("../../pura.conf")).unwrap(),
        Limits::default()
    );
    let limits = Limits::parse("MaxDownloads = 3\nSplitThresholdMiB=5 # custom").unwrap();
    assert_eq!(
        limits,
        Limits {
            total: 3,
            per_file: 3,
            threshold: 5 * MIB
        }
    );
    for line in [
        "MaxDownloads=0",
        "MaxSegmentsPerPackage=-1",
        "SplitThresholdMiB=18446744073709551615",
        "MirrorJobs=2",
    ] {
        assert!(Limits::parse(line).is_err());
    }
}

#[test]
fn only_first_server_is_used_and_native_settings_survive() {
    let text = "[options]\nParallelDownloads = 10\nDownloadUser = alpm\nSigLevel = PackageRequired\n[core]\nServer = https://first.example/core\nServer = https://slow.example/core\n[extra]\nServer = https://other.example/extra\n";
    let (config, servers) = overlay(text, "http://127.0.0.1:123/token/", 32).unwrap();
    assert_eq!(
        servers.iter().map(Url::as_str).collect::<Vec<_>>(),
        ["https://first.example/core", "https://other.example/extra"]
    );
    assert_eq!(config.matches("CacheServer = ").count(), 2);
    assert_eq!(
        config
            .lines()
            .filter(|line| !line.starts_with("CacheServer"))
            .collect::<Vec<_>>()
            .join("\n"),
        text.trim().replace("= 10", "= 32")
    );
    for extra in [
        "CacheServer = https://cache",
        "XferCommand = /bin/foo",
        "[local]\nServer = file:///tmp/local",
    ] {
        assert!(overlay(&format!("{text}{extra}"), "unused", 32).is_none());
    }
}

struct Fixture {
    task: JoinHandle<()>,
    service: Arc<Service>,
    ranges: Arc<AtomicUsize>,
    data: Bytes,
}

impl Drop for Fixture {
    fn drop(&mut self) {
        self.task.abort();
    }
}

impl Fixture {
    fn new(mode: &'static str, limits: Limits) -> Self {
        let data = Bytes::from(
            (0..(2 * 1024 * 1024 + 13))
                .map(|x| (x % 251) as u8)
                .collect::<Vec<_>>(),
        );
        let ranges = Arc::new(AtomicUsize::new(0));
        let origin = hyper::Server::bind(&([127, 0, 0, 1], 0).into());
        let addr = origin.local_addr();
        let bytes = data.clone();
        let requests = ranges.clone();
        let server = origin.serve(make_service_fn(move |_| {
            let data = bytes.clone();
            let requests = requests.clone();
            async move {
                Ok::<_, Infallible>(service_fn(move |req: Request<Body>| {
                    let data = data.clone();
                    let requests = requests.clone();
                    async move {
                        if req.uri().path().ends_with("missing.pkg.tar.zst") {
                            return Ok::<_, Infallible>(
                                Response::builder().status(404).body(Body::empty()).unwrap(),
                            );
                        }
                        if mode == "redirect" && req.uri().path() != "/asset" {
                            // Only the opening request resolves the redirect. All
                            // remaining GETs must use the resolved URL and query.
                            assert_eq!(req.headers().get(RANGE).unwrap(), "bytes=12345-");
                            return Ok(Response::builder()
                                .status(302)
                                .header("Location", "/asset?key=example")
                                .body(Body::empty())
                                .unwrap());
                        }
                        if mode == "redirect" {
                            assert_eq!(req.uri().query(), Some("key=example"));
                        }
                        let mut response = Response::builder().header(ACCEPT_RANGES, "bytes");
                        let mut payload = data.clone();
                        if let Some(range) = req.headers().get(RANGE) {
                            requests.fetch_add(1, SeqCst);
                            let (a, b) = range.to_str().unwrap()[6..].split_once('-').unwrap();
                            let start: usize = a.parse().unwrap();
                            let end = b.parse().unwrap_or(data.len() - 1);
                            if mode == "hold" {
                                let body = Body::wrap_stream(futures::stream::pending::<
                                    std::io::Result<Bytes>,
                                >());
                                return Ok(response
                                    .status(206)
                                    .header(
                                        CONTENT_RANGE,
                                        format!("bytes {start}-{end}/{}", 512 * MIB),
                                    )
                                    .header(CONTENT_LENGTH, end - start + 1)
                                    .body(body)
                                    .unwrap());
                            }
                            if mode != "ignore" {
                                let total = data.len() + usize::from(mode == "wrong");
                                response = response
                                    .status(206)
                                    .header(CONTENT_RANGE, format!("bytes {start}-{end}/{total}"));
                                payload = data.slice(start..=end);
                            }
                            if mode == "redirect" {
                                response.headers_mut().unwrap().remove(ACCEPT_RANGES);
                            }
                            if mode == "truncated" {
                                response = response.header(CONTENT_LENGTH, payload.len());
                                payload = payload.slice(..payload.len() - 1);
                            }
                        }
                        let n = payload.len();
                        let opening = req
                            .headers()
                            .get(RANGE)
                            .is_none_or(|value| value.as_bytes().ends_with(b"-"));
                        let body = Body::wrap_stream(futures::stream::unfold(
                            payload,
                            move |mut bytes| async move {
                                if bytes.is_empty() {
                                    return None;
                                }
                                let slow_start = opening && bytes.len() == n;
                                sleep(Duration::from_millis(if slow_start {
                                    120
                                } else if mode == "hold" {
                                    80
                                } else {
                                    2
                                }))
                                .await;
                                let len = bytes.len().min(if slow_start { 8192 } else { 65536 });
                                Some((Ok::<_, std::io::Error>(bytes.split_to(len)), bytes))
                            },
                        ));
                        if mode == "hold" {
                            response = response.header(CONTENT_LENGTH, 512 * MIB);
                        } else if mode != "truncated" || req.headers().get(RANGE).is_none() {
                            response = response.header(CONTENT_LENGTH, n);
                        }
                        Ok::<_, Infallible>(response.body(body).unwrap())
                    }
                }))
            }
        }));
        let service = Arc::new(Service {
            prefix: "/private/".to_owned(),
            received: vec![Arc::new(AtomicU64::new(0))],
            servers: vec![format!("http://{addr}/repo").parse().unwrap()],
            client: Client::builder()
                .no_proxy()
                .http1_only()
                .redirect(redirect::Policy::none())
                .build()
                .unwrap(),
            budget: Arc::new(Budget::new(limits)),
        });
        Self {
            task: tokio::spawn(async move { server.await.unwrap() }),
            service,
            ranges,
            data,
        }
    }

    async fn get(&self, file: &str) -> Bytes {
        let request = Request::get(format!("/private/0/{file}"))
            .body(Body::empty())
            .unwrap();
        let response = self.service.clone().handle(request).await.unwrap();
        assert_eq!(response.status(), 200);
        timeout(Duration::from_secs(5), hyper::body::to_bytes(response))
            .await
            .unwrap()
            .unwrap()
    }
}

fn test_limits() -> Limits {
    Limits {
        total: 4,
        per_file: 3,
        threshold: MIB,
    }
}

#[tokio::test]
async fn range_errors_keep_exact_bytes() {
    for mode in ["ok", "wrong", "ignore", "truncated"] {
        let fixture = Fixture::new(mode, test_limits());
        assert_eq!(fixture.get("x.pkg.tar.zst").await, fixture.data);
        assert!(fixture.ranges.load(SeqCst) > 0, "{mode}");
    }
}

#[tokio::test]
async fn threshold_signature_and_opaque_paths() {
    let f = Fixture::new(
        "ok",
        Limits {
            threshold: 2 * MIB + 13,
            ..test_limits()
        },
    );
    assert_eq!(f.get("exact.pkg.tar.zst").await, f.data);
    for uri in [
        "/private/0/../x.pkg.tar.zst",
        "/private/0/x.pkg.tar.zst?other",
        "/private/1/foo.pkg.tar.zst",
        "/private/0/core.db",
        "/invalid/0/x.pkg.tar.zst",
    ] {
        assert!(
            f.service
                .target(&Request::get(uri).body(Body::empty()).unwrap())
                .is_none()
        );
    }
    assert_eq!(f.ranges.load(SeqCst), 0);
    let f = Fixture::new("ok", test_limits());
    assert_eq!(f.get("exact.pkg.tar.zst.sig").await, f.data);
    assert_eq!(f.ranges.load(SeqCst), 0);
}

#[tokio::test]
async fn occupied_slots_delay_splitting_until_available() {
    use hyper::body::HttpBody;
    let f = Fixture::new("ok", test_limits());
    let budget = &f.service.budget;
    let slots = [
        budget.primary().await.unwrap(),
        budget.primary().await.unwrap(),
        budget.primary().await.unwrap(),
    ];
    let request = Request::get("/private/0/large.pkg.tar.zst")
        .body(Body::empty())
        .unwrap();
    let mut response = f.service.clone().handle(request).await.unwrap().into_body();
    let mut bytes = Vec::new();
    for _ in 0..2 {
        bytes.extend_from_slice(&response.data().await.unwrap().unwrap());
    }
    assert_eq!(f.ranges.load(SeqCst), 0);
    drop(slots);
    bytes.extend_from_slice(&hyper::body::to_bytes(response).await.unwrap());
    assert_eq!(bytes, f.data);
    assert!(f.ranges.load(SeqCst) > 0);
}

#[tokio::test]
async fn simultaneous_archives_share_one_limit() {
    let f = Fixture::new("ok", test_limits());
    let (a, b, c) = tokio::join!(
        f.get("a.pkg.tar.zst"),
        f.get("b.pkg.tar.zst"),
        f.get("c.pkg.tar.zst")
    );
    assert!(a == f.data && b == f.data && c == f.data);
    assert!(f.ranges.load(SeqCst) > 0);
    let held = timeout(Duration::from_secs(1), async {
        let mut slots = Vec::new();
        for _ in 0..test_limits().total {
            slots.push(f.service.budget.primary().await.unwrap());
        }
        slots
    })
    .await
    .unwrap();
    assert_eq!(held.len(), 4);
}

#[tokio::test]
async fn native_retry_reserves_only_its_slot_and_never_deadlocks() {
    let f = Fixture::new("ok", test_limits());
    let missing = || {
        Request::get("/private/0/missing.pkg.tar.zst")
            .body(Body::empty())
            .unwrap()
    };
    assert_eq!(
        f.service.clone().handle(missing()).await.unwrap().status(),
        404
    );
    assert_eq!(f.get("a.pkg.tar.zst").await, f.data);
    assert!(f.ranges.load(SeqCst) > 0);
    for _ in 1..=test_limits().total {
        let result = timeout(Duration::from_secs(2), f.service.clone().handle(missing()))
            .await
            .unwrap()
            .unwrap();
        assert_eq!(result.status(), 404);
    }
    assert!(f.service.budget.primary().await.is_err());
}

#[test]
fn https_cdn_redirects_reject_downgrade_and_credentials() {
    let from = Url::parse("https://repo.example/pkg").unwrap();
    let allowed = |url| redirect_allowed(&from, &Url::parse(url).unwrap());
    assert!(allowed("https://cdn.example/archive?key=value"));
    assert!(allowed("https://repo.example/pkg2"));
    for url in [
        "http://repo.example/pkg",
        "https://u:p@cdn.example/pkg",
        "https://127.0.0.1/",
        "https://localhost/",
        "https://foo.local/",
        "https://cdn.example:8080/",
    ] {
        assert!(!allowed(url), "{url}");
    }
}

#[tokio::test]
async fn resumed_download_splits_absolute_ranges_after_redirect() {
    let f = Fixture::new("redirect", test_limits());
    let req = Request::get("/private/0/example.pkg.tar.zst")
        .header(RANGE, "bytes=12345-")
        .body(Body::empty())
        .unwrap();
    let response = f.service.clone().handle(req).await.unwrap();
    assert_eq!(response.status(), 206);
    assert_eq!(
        response.headers()[CONTENT_LENGTH],
        (f.data.len() - 12345).to_string()
    );
    assert_eq!(
        response.headers()[CONTENT_RANGE],
        format!("bytes 12345-{}/{}", f.data.len() - 1, f.data.len())
    );
    let body = hyper::body::to_bytes(response).await.unwrap();
    assert!(body == f.data.slice(12345..));
    assert!(f.ranges.load(SeqCst) > 1);
}

#[tokio::test]
async fn invalid_resume_never_publishes_the_wrong_suffix() {
    for mode in ["ignore", "wrong"] {
        let f = Fixture::new(mode, test_limits());
        let req = Request::get("/private/0/example.pkg.tar.zst")
            .header(RANGE, "bytes=12345-")
            .body(Body::empty())
            .unwrap();
        assert_eq!(f.service.clone().handle(req).await.unwrap().status(), 404);
    }
}

#[tokio::test]
async fn default_limits_reassign_spare_slots_and_release_on_cancel() {
    use hyper::body::HttpBody;
    let f = Fixture::new("hold", Limits::default());
    let budget = &f.service.budget;
    let mut small = Vec::new();
    for _ in 1..budget.limits.total {
        small.push(budget.primary().await.unwrap());
    }
    let request = Request::get("/private/0/big.pkg.tar.zst")
        .body(Body::empty())
        .unwrap();
    let mut body = f.service.clone().handle(request).await.unwrap().into_body();
    // The server holds every range request open. Drive the main stream
    // independently, without allocating a 512 MiB fixture.
    for _ in 0..2 {
        body.data().await.unwrap().unwrap();
    }
    assert_eq!(f.ranges.load(SeqCst), 0);
    // One slot belongs to the main GET. Verify both the shared and file caps.
    for (other, expected) in [(8, 1), (6, 3), (0, 3)] {
        small.truncate(other);
        body.data().await.unwrap().unwrap();
        timeout(Duration::from_secs(4), async {
            while f.ranges.load(SeqCst) < expected {
                body.data().await.unwrap().unwrap();
            }
        })
        .await
        .unwrap();
        assert_eq!(f.ranges.load(SeqCst), expected);
    }
    drop(body);
    drop(small);
    timeout(Duration::from_secs(2), async {
        let mut all = Vec::new();
        for _ in 0..budget.limits.total {
            all.push(budget.primary().await.unwrap());
        }
    })
    .await
    .unwrap();
}
