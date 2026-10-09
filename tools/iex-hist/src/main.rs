//! Daily bars from IEX's free historical market data (HIST).
//!
//! Reads one trading day's TOPS feed, `YYYYMMDD_IEXTP1_TOPS1.6.pcap.gz`, from
//! stdin as IEX publishes it (gzip around a pcapng capture of IEX-TP packets)
//! and writes one CSV row per symbol to stdout:
//!
//!   symbol,open,high,low,close,volume,trades,close_ns,close_source
//!
//! A day's file is ~10 GB compressed and well over a billion messages, nearly
//! all quote updates; only trade reports (and IEX's official closing price for
//! its own listings) matter here, so the file is streamed, never stored.
//!
//! These are IEX-ONLY bars: trades executed on IEX, not the consolidated tape.
//! The close is the last regular-session round-lot trade on IEX (the way the
//! tape sets a last sale), or any regular-session trade where there was no
//! round lot, or IEX's official closing price for securities IEX lists.
//! Prices carry four implied decimals in the feed; volumes are shares.

use flate2::read::MultiGzDecoder;
use std::collections::HashMap;
use std::io::{self, BufReader, BufWriter, Read, Write};

thread_local! {
    /// IEX_HIST_DEBUG_SYMBOL: print that symbol's trades to stderr.
    static DEBUG: Option<String> = std::env::var("IEX_HIST_DEBUG_SYMBOL").ok();
}

/// Sale condition flags (TOPS 1.6, Trade Report Message).
const EXTENDED_HOURS: u8 = 0x40;
const ODD_LOT: u8 = 0x20;

#[derive(Default)]
struct Bar {
    open: Option<i64>,
    high: i64,
    low: i64,
    volume: u64,
    trades: u64,
    /// Last regular-session round-lot trade (price, ns).
    close_round: Option<(i64, i64)>,
    /// Last regular-session trade of any size (price, ns).
    close_any: Option<(i64, i64)>,
    /// IEX official closing price, for IEX-listed securities (price, ns).
    official: Option<(i64, i64)>,
}

fn u16le(b: &[u8]) -> u16 {
    u16::from_le_bytes([b[0], b[1]])
}
fn u32le(b: &[u8]) -> u32 {
    u32::from_le_bytes([b[0], b[1], b[2], b[3]])
}
fn i64le(b: &[u8]) -> i64 {
    i64::from_le_bytes(b[..8].try_into().unwrap())
}

fn symbol(b: &[u8]) -> String {
    String::from_utf8_lossy(b).trim_end().to_string()
}

/// One IEX-TP message.
fn on_message(m: &[u8], bars: &mut HashMap<String, Bar>) {
    match m.first() {
        // Trade Report: type, flags, timestamp, symbol(8), size u32, price i64, trade id.
        Some(b'T') if m.len() >= 30 => {
            let flags = m[1];
            if flags & EXTENDED_HOURS != 0 {
                return;
            }
            let ts = i64le(&m[2..10]);
            let size = u32le(&m[18..22]) as u64;
            let price = i64le(&m[22..30]);
            let sym = symbol(&m[10..18]);
            if DEBUG.with(|d| d.as_deref() == Some(sym.as_str())) {
                eprintln!("trade {sym} ts={ts} flags={flags:#04x} size={size} price={}", price as f64 / 1e4);
            }
            let bar = bars.entry(sym).or_default();
            bar.volume += size;
            bar.trades += 1;
            bar.close_any = Some((price, ts));
            // The consolidated tape sets open, high, low and last sale from
            // round lots only: an odd lot (under 100 shares) is not last-sale
            // eligible. Counting them put Coca-Cola's IEX low 36 cents under
            // the day's official low.
            if flags & ODD_LOT == 0 {
                if bar.open.is_none() {
                    bar.open = Some(price);
                    bar.high = price;
                    bar.low = price;
                }
                bar.high = bar.high.max(price);
                bar.low = bar.low.min(price);
                bar.close_round = Some((price, ts));
            }
        }
        // Official Price: type, price type ('Q' open / 'M' close), timestamp, symbol, price.
        Some(b'X') if m.len() >= 26 && m[1] == b'M' => {
            let ts = i64le(&m[2..10]);
            let price = i64le(&m[18..26]);
            bars.entry(symbol(&m[10..18])).or_default().official = Some((price, ts));
        }
        _ => {}
    }
}

/// One captured Ethernet frame carrying an IEX-TP segment over UDP/IPv4.
fn on_packet(pkt: &[u8], bars: &mut HashMap<String, Bar>) {
    if pkt.len() < 14 + 20 + 8 + 40 {
        return;
    }
    let ihl = ((pkt[14] & 0x0f) as usize) * 4;
    let p = 14 + ihl + 8;
    if pkt.len() < p + 40 {
        return;
    }
    let count = u16le(&pkt[p + 14..p + 16]) as usize;
    let mut q = p + 40;
    for _ in 0..count {
        if q + 2 > pkt.len() {
            return;
        }
        let len = u16le(&pkt[q..q + 2]) as usize;
        let end = q + 2 + len;
        if end > pkt.len() {
            return;
        }
        on_message(&pkt[q + 2..end], bars);
        q = end;
    }
}

fn price(v: i64) -> String {
    format!("{:.4}", v as f64 / 10_000.0)
}

fn main() -> io::Result<()> {
    let stdin = io::stdin();
    let mut r = BufReader::with_capacity(8 << 20, MultiGzDecoder::new(BufReader::with_capacity(8 << 20, stdin.lock())));
    let mut bars: HashMap<String, Bar> = HashMap::new();
    let mut head = [0u8; 8];
    let mut body: Vec<u8> = Vec::with_capacity(1 << 16);
    // A stream that ends mid-block (an interrupted download) still yields the
    // bars read so far, but the exit status says the day is incomplete, so the
    // caller can refuse to store it.
    let mut truncated: Option<io::Error> = None;
    loop {
        // pcapng block: type u32, total length u32, body, total length u32.
        match r.read_exact(&mut head) {
            Ok(()) => {}
            Err(e) if e.kind() == io::ErrorKind::UnexpectedEof => break,
            Err(e) => {
                truncated = Some(e);
                break;
            }
        }
        let btype = u32le(&head[0..4]);
        let blen = u32le(&head[4..8]) as usize;
        if blen < 12 {
            truncated = Some(io::Error::new(io::ErrorKind::InvalidData, "bad pcapng block length"));
            break;
        }
        body.resize(blen - 8, 0);
        if let Err(e) = r.read_exact(&mut body) {
            truncated = Some(e);
            break;
        }
        // Enhanced Packet Block: interface, ts hi, ts lo, captured len, original len, data.
        if btype == 6 && body.len() >= 20 {
            let cap = u32le(&body[12..16]) as usize;
            if 20 + cap <= body.len() {
                on_packet(&body[20..20 + cap], &mut bars);
            }
        }
    }

    let out = io::stdout();
    let mut w = BufWriter::new(out.lock());
    writeln!(w, "symbol,open,high,low,close,volume,trades,close_ns,close_source")?;
    let mut symbols: Vec<_> = bars.keys().cloned().collect();
    symbols.sort();
    for s in symbols {
        let b = &bars[&s];
        // A day with only odd-lot trades has no tape-eligible open/high/low;
        // its single odd-lot close is all there is, so the bar is flat on it.
        let open = match (b.open, b.close_any) {
            (Some(o), _) => o,
            (None, Some((p, _))) => p,
            _ => continue,
        };
        let (close, ns, src) = match (b.official, b.close_round, b.close_any) {
            (Some((p, t)), _, _) => (p, t, "official"),
            (None, Some((p, t)), _) => (p, t, "round_lot"),
            (None, None, Some((p, t))) => (p, t, "odd_lot"),
            _ => continue,
        };
        let (high, low) = if b.open.is_some() { (b.high, b.low) } else { (open, open) };
        writeln!(w, "{},{},{},{},{},{},{},{},{}", s, price(open), price(high), price(low),
                 price(close), b.volume, b.trades, ns, src)?;
    }
    w.flush()?;
    if let Some(e) = truncated {
        eprintln!("iex-hist-bars: stream ended early: {e}");
        std::process::exit(2);
    }
    Ok(())
}
