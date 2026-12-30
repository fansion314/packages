use super::{Limits, MIB, Service, TIMEOUT, check_range};
use anyhow::{Result, ensure};
use hyper::body::Bytes;
use hyper::header::{ACCEPT_ENCODING, ETAG, HeaderValue, IF_RANGE, LAST_MODIFIED, RANGE};
use reqwest::{Client, Response, Url};
use std::collections::{HashMap, VecDeque};
use std::sync::atomic::{AtomicBool, AtomicU64, AtomicUsize, Ordering::Relaxed};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};
use tokio::sync::{OwnedSemaphorePermit, Semaphore};
use tokio::task::JoinHandle;
use tokio::time::timeout;

const BLOCK: u64 = 32 * MIB;
// After the first extra stream, give a busy mirror time to accept
// additional requests. The first range still starts at the 100 ms sample.
const RAMP_INTERVAL: Duration = Duration::from_secs(1);

// Reuse the opening GET as the sample. A cold connection can greatly
// overestimate the remaining time, so also bound the initial fan-out
// by the number of blocks. This avoids a burst of tiny range requests.
fn streams(remaining: u64, received: u64, elapsed: Duration, limit: usize) -> usize {
    let seconds = remaining as f64 * elapsed.as_secs_f64() / received.max(1) as f64;
    if seconds < 2.0 {
        return 1;
    }
    let useful = (seconds / 6.0).ceil() as usize;
    let blocks = remaining.div_ceil(BLOCK) as usize;
    useful.min(blocks).max(2).min(limit)
}

pub(super) struct Budget {
    pub limits: Limits,
    slots: Arc<Semaphore>,
    // libalpm does not report when a native retry finishes. Reserve just
    // one permit for each handoff, conservatively until this transaction ends.
    native: tokio::sync::Mutex<Vec<OwnedSemaphorePermit>>,
    pending: Mutex<HashMap<usize, u64>>,
    next_id: AtomicUsize,
    peak: AtomicUsize,
    ranges: AtomicUsize,
    pub(super) trace: bool,
}

impl Budget {
    pub fn new(limits: Limits) -> Self {
        Self {
            limits,
            slots: Arc::new(Semaphore::new(limits.total)),
            native: tokio::sync::Mutex::new(Vec::new()),
            pending: Mutex::default(),
            next_id: AtomicUsize::new(0),
            peak: AtomicUsize::new(0),
            ranges: AtomicUsize::new(0),
            trace: std::env::var("PURA_TRACE").as_deref() == Ok("1"),
        }
    }

    pub async fn primary(&self) -> Result<OwnedSemaphorePermit> {
        let permit = self.slots.clone().acquire_owned().await?;
        self.record();
        Ok(permit)
    }

    fn record(&self) {
        self.peak
            .fetch_max(self.limits.total - self.slots.available_permits(), Relaxed);
    }

    pub async fn fallback(&self) {
        let mut native = self.native.lock().await;
        if let Ok(slot) = self.primary().await {
            native.push(slot);
            if native.len() == self.limits.total {
                // All capacity belongs to pacman. Wake queued requests so
                // they can use the native path rather than wait forever.
                self.slots.close();
            }
        }
    }

    pub fn report(&self) {
        if self.trace {
            eprintln!(
                "pura: peak_slots={} range_requests={} limit={} per_package={}",
                self.peak.load(Relaxed),
                self.ranges.load(Relaxed),
                self.limits.total,
                self.limits.per_file
            );
        }
    }
}

struct Piece {
    // The task holds its permit until consumed or cancelled, even if the
    // caller drops a pending transfer before the runtime observes abort().
    task: JoinHandle<(Result<Bytes>, OwnedSemaphorePermit)>,
}

impl Drop for Piece {
    fn drop(&mut self) {
        self.task.abort();
    }
}

struct Source {
    client: Client,
    url: Url,
    filename: String,
    size: u64,
    validator: Option<HeaderValue>,
    // One unconfirmed range at a time. After the server accepts it, the
    // next range can open while earlier response bodies keep arriving.
    can_expand: AtomicBool,
}

impl Source {
    async fn read(&self, start: u64, end: u64) -> Result<Bytes> {
        let mut req = self
            .client
            .get(self.url.clone())
            .header(ACCEPT_ENCODING, "identity")
            .header(RANGE, format!("bytes={start}-{}", end - 1));
        if let Some(value) = &self.validator {
            req = req.header(IF_RANGE, value);
        }
        let mut response = timeout(TIMEOUT, req.send())
            .await?
            .map_err(reqwest::Error::without_url)?;
        check_range(&response, start, end, self.size)?;
        self.can_expand.store(true, Relaxed);
        let length = (end - start) as usize;
        let mut data = Vec::with_capacity(length);
        while let Some(chunk) = timeout(TIMEOUT, response.chunk())
            .await?
            .map_err(reqwest::Error::without_url)?
        {
            ensure!(data.len() + chunk.len() <= length, "overlong range");
            data.extend_from_slice(&chunk);
        }
        ensure!(data.len() == length, "truncated range");
        Ok(data.into())
    }
}

// Start with one ordinary, streaming GET. When a spare connection appears,
// cut the *unread* tail into adjacent ranges. Keep the original GET as a
// fallback until the first range is complete and validated.
pub(super) struct Transfer {
    budget: Arc<Budget>,
    id: usize,
    source: Arc<Source>,
    main: Option<(Response, OwnedSemaphorePermit)>,
    buffered: Bytes,
    offset: u64,
    cut: u64,
    issued: u64,
    block: u64,
    split: bool,
    started: Instant,
    next_expansion: Instant,
    received: Arc<AtomicU64>,
    initial_bytes: u64,
    limit: usize,
    pieces: VecDeque<Piece>,
}

impl Transfer {
    pub fn new(
        service: &Service,
        repo: usize,
        slot: OwnedSemaphorePermit,
        reply: Response,
        filename: &str,
        span: std::ops::Range<u64>,
        split: bool,
    ) -> Self {
        let size = span.end;
        let budget = service.budget.clone();
        let count = budget.limits.per_file;
        let received = service.received[repo].clone();
        let validator = reply
            .headers()
            .get(ETAG)
            .filter(|v| !v.as_bytes().starts_with(b"W/"))
            .or_else(|| reply.headers().get(LAST_MODIFIED))
            .cloned();
        let source = Arc::new(Source {
            client: service.client.clone(),
            url: reply.url().clone(),
            filename: filename.to_owned(),
            can_expand: AtomicBool::new(true),
            size,
            validator,
        });
        Self {
            id: budget.next_id.fetch_add(1, Relaxed),
            budget,
            source,
            main: Some((reply, slot)),
            buffered: Bytes::new(),
            offset: span.start,
            cut: size,
            issued: 0,
            block: 0,
            split: split && count > 1,
            started: Instant::now(),
            next_expansion: Instant::now(),
            initial_bytes: received.load(Relaxed),
            received,
            limit: count,
            pieces: VecDeque::new(),
        }
    }

    fn fill(&mut self) {
        let active = self.pieces.len() + usize::from(self.main.is_some());
        if !self.split
            || active >= self.limit
            || (active >= 2 && Instant::now() < self.next_expansion)
            || !self.source.can_expand.load(Relaxed)
            || self.issued == self.source.size
            || self.started.elapsed() < Duration::from_millis(100)
        {
            return;
        }
        let mut pending = self.budget.pending.lock().unwrap();
        let mut start = self.issued;
        if start == 0 {
            let left = self.source.size - self.offset;
            self.limit = streams(
                left,
                // Concurrent small packages share this same mirror. Do not
                // mistake their use of the link for a slow single connection.
                self.received.load(Relaxed).wrapping_sub(self.initial_bytes),
                self.started.elapsed(),
                self.budget.limits.per_file,
            );
            if left < 512 * 1024 || self.limit == 1 {
                if self.budget.trace {
                    eprintln!(
                        "pura: keeping single stream remaining={left} received={} elapsed_ms={}",
                        self.received.load(Relaxed).wrapping_sub(self.initial_bytes),
                        self.started.elapsed().as_millis()
                    );
                }
                pending.remove(&self.id);
                self.split = false;
                return;
            }
            self.block = left.div_ceil(self.limit as u64).clamp(256 * 1024, BLOCK);
            start = self.offset + self.block;
        }
        pending.insert(self.id, self.source.size - start);
        if pending
            .values()
            .any(|&remaining| remaining > self.source.size - start)
        {
            return;
        }
        let Ok(permit) = self.budget.slots.clone().try_acquire_owned() else {
            return;
        };
        pending.remove(&self.id);
        drop(pending);
        self.budget.record();
        if self.issued == 0 {
            self.cut = start;
        }
        let end = start.saturating_add(self.block).min(self.source.size);
        let source = self.source.clone();
        source.can_expand.store(false, Relaxed);
        self.next_expansion = Instant::now() + RAMP_INTERVAL;
        self.budget.ranges.fetch_add(1, Relaxed);
        if self.budget.trace {
            eprintln!(
                "pura: range {} {start}..{end} file_slots={} global_slots={}",
                source.filename,
                active + 1,
                self.budget.limits.total - self.budget.slots.available_permits()
            );
        }
        let task = tokio::spawn(async move { (source.read(start, end).await, permit) });
        self.pieces.push_back(Piece { task });
        self.issued = end;
    }

    async fn resume(&mut self) -> Result<()> {
        self.pieces.clear();
        self.budget.pending.lock().unwrap().remove(&self.id);
        self.split = false;
        self.cut = self.source.size;
        if self.main.is_none() {
            let slot = self.budget.primary().await?;
            let mut req = self
                .source
                .client
                .get(self.source.url.clone())
                .header(ACCEPT_ENCODING, "identity")
                .header(RANGE, format!("bytes={}-", self.offset));
            if let Some(value) = &self.source.validator {
                req = req.header(IF_RANGE, value);
            }
            let response = timeout(TIMEOUT, req.send())
                .await?
                .map_err(reqwest::Error::without_url)?;
            check_range(&response, self.offset, self.cut, self.cut)?;
            self.main = Some((response, slot));
        }
        Ok(())
    }

    pub async fn next(&mut self) -> Result<Option<Bytes>> {
        if self.offset == self.source.size {
            return Ok(None);
        }
        self.fill();
        if self.offset >= self.cut {
            if !self.pieces.is_empty() {
                // Keep filling spare slots while an earlier range is being
                // served. The primary stream stops driving fill at the cut.
                let result = loop {
                    let can_grow = self.issued < self.source.size
                        && self.pieces.len() + usize::from(self.main.is_some()) < self.limit;
                    let front = self.pieces.front_mut().unwrap();
                    tokio::select! {
                        value = &mut front.task => break value?.0,
                        _ = tokio::time::sleep(RAMP_INTERVAL), if can_grow => self.fill(),
                    }
                };
                self.pieces.pop_front();
                match result {
                    Ok(bytes) => {
                        self.main = None;
                        self.buffered = Bytes::new();
                        self.offset += bytes.len() as u64;
                        return Ok(Some(bytes));
                    }
                    Err(err) => {
                        if self.budget.trace {
                            eprintln!(
                                "pura: {} resuming single stream at {} ({err})",
                                self.source.filename, self.offset
                            );
                        }
                        log::debug!("resuming single stream: {err:#}");
                    }
                }
            }
            // Also handles a competing package taking the last available
            // slot. Never wait for a new permit while holding a queued one.
            self.resume().await?;
        }
        if self.buffered.is_empty() {
            let (reply, _) = self.main.as_mut().unwrap();
            let Some(chunk) = timeout(TIMEOUT, reply.chunk())
                .await?
                .map_err(reqwest::Error::without_url)?
            else {
                ensure!(self.source.size == u64::MAX, "truncated archive");
                return Ok(None);
            };
            self.buffered = chunk;
        }
        let len = (self.cut - self.offset).min(self.buffered.len() as u64) as usize;
        self.received.fetch_add(len as u64, Relaxed);
        self.offset += len as u64;
        Ok(Some(self.buffered.split_to(len)))
    }

    pub async fn cancel(&mut self) {
        self.pieces.clear();
        self.main = None;
        self.budget.fallback().await;
    }
}

impl Drop for Transfer {
    fn drop(&mut self) {
        self.budget.pending.lock().unwrap().remove(&self.id);
    }
}

#[test]
fn choose_streams_from_remaining_time() {
    let elapsed = Duration::from_millis(100);
    assert_eq!(streams(19 * MIB, MIB, elapsed, 16), 1);
    assert_eq!(streams(20 * MIB, MIB, elapsed, 16), 2);
    assert_eq!(streams(150 * MIB, MIB, elapsed, 16), 3);
    assert_eq!(streams(1500 * MIB, MIB, elapsed, 16), 16);
    assert_eq!(streams(1500 * MIB, MIB, elapsed, 1), 1);
    assert_eq!(streams(88 * MIB, 1024, elapsed, 16), 3);
    assert_eq!(streams(16 * MIB, 1024, elapsed, 16), 2);
}
