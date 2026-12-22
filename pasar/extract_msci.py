#!/usr/bin/env python3
"""Tulis data/pasar/msci.json dari teks factsheet MSCI Indonesia Index (USD, net).

  python3 pasar/extract_msci.py data/pasar/source/msci-indonesia-index-net-2026-11-30.pdf \
      --prev-pdf data/pasar/source/msci-indonesia-index-net-2026-10-30.pdf

Teks = `pdftotext -raw`: satu baris tabel tetap satu baris teks. Mode polos dulu dipakai, tapi urutan
kolomnya berubah antara factsheet Oktober dan November 2026. Factsheet bulan sebelumnya hanya dipakai untuk
P/E dan P/BV pembanding (berapa valuasi bergeser dalam sebulan). Konteks di luar factsheet
(siaran pers OJK, rilis MSCI) diambil dari data/pasar/msci_context.json, yang isinya disalin verbatim
dari sumbernya dan diperiksa ulang oleh pasar/verify.py.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "pasar" / "msci.json"
CONTEXT = ROOT / "data" / "pasar" / "msci_context.json"

INDICES = ("MSCI Indonesia", "MSCI Emerging Markets", "MSCI ACWI IMI")
KEYS = ("indonesia", "em", "acwi_imi")
PERIODS = ("1m", "3m", "1y", "ytd", "3y", "5y", "10y", "since_2000")
SECTOR_KEYS = {"Communication Services": "Comm Srvcs"}
MONTHS = {m: i for i, m in enumerate(
    ("JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"), 1)}


def find(lines: list[str], text: str, start: int = 0) -> int:
    for i in range(start, len(lines)):
        if lines[i].strip().startswith(text):
            return i
    raise ValueError(f"baris {text!r} tidak ada setelah {start}")


def as_of(lines: list[str]) -> str:
    i = find(lines, "INDEX PERFORMANCE")
    m = re.search(r"\((\w{3}) (\d{1,2}), (\d{4})\)", lines[i])
    assert m, lines[i]
    return dt.date(int(m.group(3)), MONTHS[m.group(1)], int(m.group(2))).isoformat()


def floats(line: str, count: int) -> list[float]:
    vals = [float(v) for v in re.findall(r"(?<!\S)-?\d+\.\d+(?!\S)", line)]
    assert len(vals) == count, (count, line)
    return vals


def parse(lines: list[str]) -> dict:
    perf_at = find(lines, "INDEX PERFORMANCE")
    fund_at = find(lines, "FUNDAMENTALS", perf_at)
    performance = {key: dict(zip(PERIODS, floats(lines[find(lines, name, perf_at)], len(PERIODS))))
                   for name, key in zip(INDICES, KEYS)}
    assert find(lines, INDICES[-1], perf_at) < fund_at, "baris performa melewati tabel fundamental"

    # Tiga baris di bawah kepala tabel fundamental tidak berlabel; urutannya sama dengan tabel performa.
    head = find(lines, "Div Yld (%) P/E P/E Fwd P/BV", fund_at)
    fundamentals = {key: dict(zip(("div_yld", "pe", "pe_fwd", "pbv"), floats(lines[head + 1 + i], 4)))
                    for i, key in enumerate(KEYS)}

    # Grafik kumulatif: tiga label nilai akhir, urut posisi di grafik (atas ke bawah). Urutan dan
    # jumlahnya ditegaskan, bukan diasumsikan diam-diam.
    cum_at = find(lines, "CUMULATIVE INDEX PERFORMANCE")
    span = re.fullmatch(r"\((\w{3}) (\d{4}) – (\w{3}) (\d{4})\)", lines[cum_at + 1].strip())
    assert span, lines[cum_at + 1]
    labels = [float(l) for l in lines[cum_at:find(lines, "ANNUAL PERFORMANCE", cum_at)]
              if re.fullmatch(r"\d+\.\d+", l.strip())]
    assert len(labels) == 3 and labels[0] > labels[1] > labels[2], labels
    cumulative = {"start": f"{span.group(2)}-{MONTHS[span.group(1)]:02d}",
                  "acwi_imi": labels[0], "em": labels[1], "indonesia": labels[2]}

    top_at = next(i for i, l in enumerate(lines) if re.match(r"TOP \d+ CONSTITUENTS", l))
    total_at = find(lines, "Total ", top_at)
    constituents = []
    for line in lines[find(lines, "Sector", top_at) + 1:total_at]:
        m = re.fullmatch(r"(.+?) (\d+\.\d+) (\d+\.\d+) (\S.*)", line.strip())
        assert m, line
        constituents.append({"name": m.group(1).title(), "float_cap_bn": float(m.group(2)),
                             "weight_pct": float(m.group(3)), "sector": m.group(4)})
    total_cap, total_wt = floats(lines[total_at], 2)

    cover = re.search(r"With\s+(\d+) constituents, the index covers about (\d+)%", " ".join(lines))
    assert cover and int(cover.group(1)) == len(constituents), (cover, len(constituents))

    sectors = []
    for line in lines[find(lines, "SECTOR WEIGHTS") + 1:]:
        found = re.findall(r"([A-Za-z][A-Za-z ]*?) (\d+(?:\.\d+)?)%", line)
        if not found:
            break
        sectors += [{"sector": SECTOR_KEYS.get(n, n), "weight_pct": float(v)} for n, v in found]

    return {"as_of": as_of(lines), "performance": performance, "fundamentals": fundamentals,
            "cumulative": cumulative, "constituents": constituents, "sectors": sectors,
            "coverage_pct": int(cover.group(2)), "total_cap": total_cap, "total_wt": total_wt}


def prev_fundamentals(pdf: Path) -> dict:
    """Factsheet bulan lalu, mode -layout: baris 'MSCI Indonesia' di tabel performa, 4 angka terakhir."""
    text = subprocess.run(["pdftotext", "-layout", str(pdf), "-"], check=True,
                          capture_output=True, text=True).stdout
    head = re.search(r"INDEX PERFORMANCE.*?\((\w{3}) (\d{1,2}), (\d{4})\)", text)
    assert head, "tabel performa tidak ketemu di factsheet pembanding"
    row = re.search(r"^\s*MSCI Indonesia\s+(.+)$", text[head.end():], re.M)
    assert row, "baris MSCI Indonesia tidak ketemu di factsheet pembanding"
    vals = [float(v) for v in row.group(1).split()]
    div_yld, pe, pe_fwd, pbv = vals[-4:]
    return {"as_of": dt.date(int(head.group(3)), MONTHS[head.group(1)], int(head.group(2))).isoformat(),
            "ytd": vals[3], "div_yld": div_yld, "pe": pe, "pe_fwd": pe_fwd, "pbv": pbv,
            "source_pdf": str(pdf.resolve().relative_to(ROOT / "data" / "pasar")),
            "source_sha256": hashlib.sha256(pdf.read_bytes()).hexdigest()}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("pdf")
    ap.add_argument("--prev-pdf", required=True)
    a = ap.parse_args()

    pdf = Path(a.pdf).resolve()
    raw = subprocess.run(["pdftotext", "-raw", str(pdf), "-"], check=True, capture_output=True, text=True).stdout
    p = parse(raw.splitlines())
    weights = round(sum(c["weight_pct"] for c in p["constituents"]), 2)
    caps = round(sum(c["float_cap_bn"] for c in p["constituents"]), 2)
    assert p["total_wt"] == 100.0 and abs(weights - 100.0) <= 0.05, weights  # pembulatan factsheet
    context = json.loads(CONTEXT.read_text(encoding="utf-8"))

    out = {
        "meta": {
            "index": "MSCI Indonesia Index (USD, net)",
            "as_of": p["as_of"],
            "constituents": len(p["constituents"]),
            "coverage_pct": p["coverage_pct"],
            "index_float_cap_bn": p["total_cap"],
            "source_pdf": str(pdf.relative_to(ROOT / "data" / "pasar")),
            "source_sha256": hashlib.sha256(pdf.read_bytes()).hexdigest(),
            "extracted": dt.date.today().isoformat(),
            "note": f"weights sum {weights:.2f} vs 100.00; cap sum {caps:.2f} vs {p['total_cap']:.2f} di factsheet (pembulatan)",
        },
        "constituents": p["constituents"],
        "sectors": p["sectors"],
        "performance": p["performance"],
        "fundamentals": p["fundamentals"],
        "cumulative": {"base": 100, **p["cumulative"]},
        "prev": prev_fundamentals(Path(a.prev_pdf)),
        "context": context,
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"wrote {OUT.relative_to(ROOT)}: as_of {p['as_of']}, {len(p['constituents'])} saham, "
          f"{len(p['sectors'])} sektor, ID ytd {p['performance']['indonesia']['ytd']}")


if __name__ == "__main__":
    main()
