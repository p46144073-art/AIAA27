#!/usr/bin/env python3
"""
Fetch official aviation weather (NOAA AWC METAR/TAF), FAA NAS airport status,
and optional FlightAware AeroAPI recent flights into static JSON files for GitHub Pages.

Also maintains a permanent, append-only (deduplicated) archive of completed flights in
data/flight-history.json and permanently backfills each record's 4D GFS Minimum Time
Track (MTT) model airborne time & residual while the flight is inside Open-Meteo's
7-day historical GFS window so backtests stay intact forever.

Zero third-party dependencies (Python 3 standard library only).
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
AVIATION_OUT = DATA_DIR / "aviation.json"
HISTORY_OUT = DATA_DIR / "flight-history.json"

USER_AGENT = "AIAA27-Aviation-Updater/1.1 (+https://github.com/p46144073-art/AIAA27)"
RAD = math.pi / 180.0
DEG = 180.0 / math.pi
EARTH_NM = 3440.065

STATIONS = [
    {"icao": "RCTP", "iata": "TPE", "name": "桃園 TPE", "tz": "Asia/Taipei", "faa": False, "lat": 25.0777, "lon": 121.2328},
    {"icao": "KSEA", "iata": "SEA", "name": "西雅圖 SEA", "tz": "America/Los_Angeles", "faa": True, "lat": 47.4489, "lon": -122.3094},
    {"icao": "KMIA", "iata": "MIA", "name": "邁阿密 MIA", "tz": "America/New_York", "faa": True, "lat": 25.7959, "lon": -80.2870},
    {"icao": "KMCO", "iata": "MCO", "name": "奧蘭多 MCO", "tz": "America/New_York", "faa": True, "lat": 28.4294, "lon": -81.3089},
    {"icao": "CYVR", "iata": "YVR", "name": "溫哥華 YVR", "tz": "America/Vancouver", "faa": False, "lat": 49.1947, "lon": -123.1792},
    {"icao": "KSFO", "iata": "SFO", "name": "舊金山 SFO", "tz": "America/Los_Angeles", "faa": True, "lat": 37.6190, "lon": -122.3749},
]
STATION_BY_ICAO = {s["icao"]: s for s in STATIONS}

TRACKED_FLIGHTS = [
    {
        "code": "CI022",
        "ident": "CAL22",
        "origin": "RCTP",
        "dest": "KSEA",
        "aircraft": "A359",
        "dep_hour_utc": 15.583,
        "tas_kt": 488,
        "detour": 1.045,
        "terminal_min": 20,
        "sched_block_min": 635,
        "baseline_air_min": 578,
        "baseline_air_range": [565, 595],
        "baseline_block_range": [595, 615],
        "baseline_source": "FlightAware / Flightradar24 公開統計（A359 實飛約 9h30–9h45，Block 約 9h55–10h10）",
    },
    {
        "code": "CI031",
        "ident": "CAL31",
        "origin": "CYVR",
        "dest": "RCTP",
        "aircraft": "B77W",
        "dep_hour_utc": 8.583,
        "tas_kt": 482,
        "detour": 1.030,
        "terminal_min": 22,
        "sched_block_min": 785,
        "baseline_air_min": 768,
        "baseline_air_range": [750, 810],
        "baseline_block_range": [775, 830],
        "baseline_source": "FlightAware / Flightradar24 公開統計（B77W 實飛約 12h30–13h30，平均約 12h48）",
    },
    {
        "code": "AS 305",
        "ident": "ASA305",
        "origin": "KSEA",
        "dest": "KMIA",
        "aircraft": "B39M",
        "dep_hour_utc": 16.217,
        "tas_kt": 452,
        "detour": 1.035,
        "terminal_min": 18,
        "sched_block_min": 354,
        "baseline_air_min": 317,
        "baseline_air_range": [300, 335],
        "baseline_block_range": [340, 365],
        "baseline_source": "FlightAware / Flightradar24 公開統計（B737 MAX 9 實飛平均約 5h17，區間 5h00–5h35）",
    },
    {
        "code": "DL347",
        "ident": "DAL347",
        "origin": "KMCO",
        "dest": "KSEA",
        "aircraft": "A21N",
        "dep_hour_utc": 13.917,
        "tas_kt": 450,
        "detour": 1.038,
        "terminal_min": 18,
        "sched_block_min": 390,
        "baseline_air_min": 348,
        "baseline_air_range": [337, 359],
        "baseline_block_range": [375, 400],
        "baseline_source": "FlightAware / Flightradar24 公開統計（A321neo 實飛約 5h37–5h59，Block 約 6h28–6h30）",
    },
    {
        "code": "UA852",
        "ident": "UAL852",
        "origin": "RCTP",
        "dest": "KSFO",
        "aircraft": "B77W",
        "dep_hour_utc": 15.333,
        "tas_kt": 484,
        "detour": 1.040,
        "terminal_min": 20,
        "sched_block_min": 700,
        "baseline_air_min": 655,
        "baseline_air_range": [635, 685],
        "baseline_block_range": [675, 715],
        "baseline_source": "TPE–SFO 東向噴流基準（大圓 5,612 nm，B77W 巡航基準）",
    },
    {
        "code": "UA1769",
        "ident": "UAL1769",
        "origin": "KSFO",
        "dest": "KMIA",
        "aircraft": "B39M",
        "dep_hour_utc": 7.333,
        "tas_kt": 452,
        "detour": 1.035,
        "terminal_min": 18,
        "sched_block_min": 331,
        "baseline_air_min": 298,
        "baseline_air_range": [285, 318],
        "baseline_block_range": [320, 345],
        "baseline_source": "SFO–MIA 橫跨美國東向基準（大圓 2,245 nm）",
    },
    {
        "code": "UA2620",
        "ident": "UAL2620",
        "origin": "KMCO",
        "dest": "KSFO",
        "aircraft": "B39M",
        "dep_hour_utc": 23.500,
        "tas_kt": 452,
        "detour": 1.035,
        "terminal_min": 18,
        "sched_block_min": 373,
        "baseline_air_min": 338,
        "baseline_air_range": [320, 360],
        "baseline_block_range": [355, 390],
        "baseline_source": "MCO–SFO 西向頂風基準（大圓 2,125 nm）",
    },
    {
        "code": "UA871",
        "ident": "UAL871",
        "origin": "KSFO",
        "dest": "RCTP",
        "aircraft": "B77W",
        "dep_hour_utc": 21.583,
        "tas_kt": 482,
        "detour": 1.030,
        "terminal_min": 22,
        "sched_block_min": 855,
        "baseline_air_min": 825,
        "baseline_air_range": [795, 860],
        "baseline_block_range": [835, 885],
        "baseline_source": "SFO–TPE 西向冬季強逆風基準（大圓 5,612 nm）",
    },
]
SPEC_BY_CODE = {s["code"]: s for s in TRACKED_FLIGHTS}


def http_get(url: str, headers: dict[str, str] | None = None, timeout: int = 20) -> str:
    req_headers = {"User-Agent": USER_AGENT}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, headers=req_headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def parse_duration_min(s: str) -> int | None:
    txt = s.strip().lower()
    m = re.match(r"^(\d+)\s*h(?:\s*(\d+)\s*m?)?$", txt)
    if m:
        return int(m.group(1)) * 60 + int(m.group(2) or 0)
    m = re.match(r"^(\d+):(\d{1,2})$", txt)
    if m:
        return int(m.group(1)) * 60 + int(m.group(2))
    try:
        v = int(round(float(txt)))
        return v if 120 <= v <= 1200 else None
    except Exception:
        return None


def parse_visib_sm(val) -> float | None:
    if val is None:
        return None
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).strip().replace("+", "")
    try:
        if " " in s and "/" in s:
            whole, frac = s.split(" ", 1)
            n, d = frac.split("/", 1)
            return float(whole) + float(n) / float(d)
        if "/" in s:
            n, d = s.split("/", 1)
            return float(n) / float(d)
        return float(s)
    except Exception:
        return None


def lowest_ceiling_ft(clouds: list[dict] | None) -> int | None:
    if not clouds:
        return None
    bases = []
    for c in clouds:
        cov = str(c.get("cover", "")).upper()
        base = c.get("base")
        if cov in ("BKN", "OVC", "VV") and isinstance(base, (int, float)):
            bases.append(int(base))
    return min(bases) if bases else None


def classify_flight_cat(ceil_ft: int | None, vis_sm: float | None, flt_cat: str | None = None) -> str:
    if flt_cat and str(flt_cat).upper() in ("VFR", "MVFR", "IFR", "LIFR"):
        return str(flt_cat).upper()
    c = ceil_ft if ceil_ft is not None else 99999
    v = vis_sm if vis_sm is not None else 99.0
    if c < 500 or v < 1.0:
        return "LIFR"
    if c < 1000 or v < 3.0:
        return "IFR"
    if c <= 3000 or v <= 5.0:
        return "MVFR"
    return "VFR"


def analyze_taf_hazards(raw_taf: str | None) -> list[str]:
    if not raw_taf:
        return []
    hazards = []
    tokens = re.findall(
        r"\b[+-]?(?:VC)?(?:MI|PR|BC|DR|BL|SH|TS|FZ)?(?:DZ|RA|SN|SG|IC|PL|GR|GS|BR|FG|FU|VA|DU|SA|HZ|PO|SQ|FC|SS|DS)+\b",
        raw_taf,
    )
    checks = [
        ("FZ", "凍雨／結冰風險 (FZ)"),
        ("TS", "雷雨對流 (TS)"),
        ("SN", "降雪／除冰風險 (SN)"),
        ("PL", "冰珠 (PL)"),
        ("FG", "濃霧低能見度 (FG)"),
        ("SQ", "颮線陣風 (SQ)"),
    ]
    joined = " ".join(tokens)
    for code, label in checks:
        if code in joined and label not in hazards:
            hazards.append(label)
    gusts = [int(m) for m in re.findall(r"\d{3}\d{2}G(\d{2,3})KT", raw_taf)]
    if gusts and max(gusts) >= 28:
        hazards.append(f"TAF 預報強陣風達 {max(gusts)} kt")
    ws = re.findall(r"\bWS\d{3}/\d{3}(\d{2,3})KT\b", raw_taf)
    if ws:
        hazards.append(f"低空風切警報 (WS {max(int(x) for x in ws)} kt)")
    return hazards


def fetch_awc_metar_taf() -> tuple[dict[str, dict], list[str]]:
    ids = ",".join(s["icao"] for s in STATIONS)
    url = f"https://aviationweather.gov/api/data/metar?ids={ids}&format=json&taf=true"
    errors: list[str] = []
    out: dict[str, dict] = {}
    try:
        raw = http_get(url)
        items = json.loads(raw)
        for item in items:
            icao = str(item.get("icaoId", "")).upper()
            if not icao:
                continue
            ceil = lowest_ceiling_ft(item.get("clouds"))
            vis = parse_visib_sm(item.get("visib"))
            cat = classify_flight_cat(ceil, vis, item.get("fltCat"))
            raw_taf = item.get("rawTaf") or ""
            out[icao] = {
                "icao": icao,
                "obsTime": item.get("reportTime") or item.get("obsTime"),
                "tempC": item.get("temp"),
                "dewpC": item.get("dewp"),
                "wdir": item.get("wdir"),
                "wspdKt": item.get("wspd"),
                "wgstKt": item.get("wgst"),
                "visibSm": vis,
                "ceilingFt": ceil,
                "altimHpa": item.get("altim"),
                "wxString": item.get("wxString") or "",
                "flightCategory": cat,
                "rawMetar": item.get("rawOb") or "",
                "rawTaf": raw_taf,
                "tafHazards": analyze_taf_hazards(raw_taf),
            }
    except Exception as exc:
        errors.append(f"AWC METAR/TAF fetch error: {exc}")
    return out, errors


def fetch_faa_nas() -> tuple[dict, list[str]]:
    url = "https://nasstatus.faa.gov/api/airport-status-information"
    target_iata = {s["iata"] for s in STATIONS if s["faa"]}
    errors: list[str] = []
    result: dict = {"updateTime": None, "airports": {iata: [] for iata in sorted(target_iata)}, "nationalCount": 0}
    try:
        xml_text = http_get(url)
        root = ET.fromstring(xml_text)
        result["updateTime"] = root.findtext("Update_Time")

        def add_event(arpt: str, kind: str, reason: str, detail: str) -> None:
            result["nationalCount"] += 1
            code = (arpt or "").strip().upper()
            if code in result["airports"]:
                result["airports"][code].append(
                    {"type": kind, "reason": reason.strip(), "detail": detail.strip()}
                )

        for gs in root.findall(".//Ground_Stop_List/Program"):
            add_event(gs.findtext("ARPT", ""), "Ground Stop", gs.findtext("Reason", ""), f"End: {gs.findtext('End_Time', 'TBD')}")
        for gd in root.findall(".//Ground_Delay_List/Ground_Delay"):
            add_event(gd.findtext("ARPT", ""), "Ground Delay", gd.findtext("Reason", ""), f"Avg {gd.findtext('Avg', '?')} / Max {gd.findtext('Max', '?')}")
        for dl in root.findall(".//Arrival_Departure_Delay_List/Delay"):
            arr = dl.find("Arrival_Departure")
            direction = arr.attrib.get("Type", "") if arr is not None else ""
            add_event(
                dl.findtext("ARPT", ""),
                f"{direction} Delay".strip(),
                dl.findtext("Reason", ""),
                f"{dl.findtext('Min', '')}–{dl.findtext('Max', '')} ({dl.findtext('Trend', '')})".strip(),
            )
        for cl in root.findall(".//Airport_Closure_List/Airport"):
            add_event(cl.findtext("ARPT", ""), "Airport Closure", cl.findtext("Reason", ""), f"{cl.findtext('Start', '')} → {cl.findtext('Reopen', '')}")
    except Exception as exc:
        errors.append(f"FAA NAS fetch error: {exc}")
    return result, errors


# --- 4D MTT GFS Backtest Archiver (mirrors index.html physics exactly) ---
def _to_vec(lat: float, lon: float) -> tuple[float, float, float]:
    return (
        math.cos(lat * RAD) * math.cos(lon * RAD),
        math.cos(lat * RAD) * math.sin(lon * RAD),
        math.sin(lat * RAD),
    )


def build_candidate_track(orig: dict, dest: dict, n_segs: int, south_shift_deg: float, label: str) -> dict:
    a = _to_vec(orig["lat"], orig["lon"])
    b = _to_vec(dest["lat"], dest["lon"])
    dot = max(-1.0, min(1.0, a[0] * b[0] + a[1] * b[1] + a[2] * b[2]))
    omega = math.acos(dot)
    sin_o = math.sin(omega) or 1.0
    pts = []
    for i in range(n_segs + 1):
        f = i / n_segs
        w1 = math.sin((1.0 - f) * omega) / sin_o
        w2 = math.sin(f * omega) / sin_o
        x = w1 * a[0] + w2 * b[0]
        y = w1 * a[1] + w2 * b[1]
        z = w1 * a[2] + w2 * b[2]
        lat = max(-80.0, min(80.0, math.atan2(z, math.hypot(x, y)) * DEG - south_shift_deg * math.sin(math.pi * f)))
        lon = math.atan2(y, x) * DEG
        pts.append((lat, lon))
    segs = []
    for i in range(n_segs):
        lat1, lon1 = pts[i]
        lat2, lon2 = pts[i + 1]
        v1 = _to_vec(lat1, lon1)
        v2 = _to_vec(lat2, lon2)
        seg_nm = math.acos(max(-1.0, min(1.0, v1[0] * v2[0] + v1[1] * v2[1] + v1[2] * v2[2]))) * EARTH_NM
        d_lon = (lon2 - lon1) * RAD
        brg = (
            math.atan2(
                math.sin(d_lon) * math.cos(lat2 * RAD),
                math.cos(lat1 * RAD) * math.sin(lat2 * RAD) - math.sin(lat1 * RAD) * math.cos(lat2 * RAD) * math.cos(d_lon),
            )
            * DEG
            + 360.0
        ) % 360.0
        lon_diff = lon2 - lon1
        if lon_diff > 180.0:
            lon_diff -= 360.0
        elif lon_diff < -180.0:
            lon_diff += 360.0
        mid_lon = lon1 + lon_diff / 2.0
        if mid_lon > 180.0:
            mid_lon -= 360.0
        elif mid_lon < -180.0:
            mid_lon += 360.0
        segs.append({"mid_lat": (lat1 + lat2) / 2.0, "mid_lon": mid_lon, "brg": brg, "nm": seg_nm})
    return {"label": label, "shift": south_shift_deg, "segs": segs}


def backfill_gfs_models(hist: dict) -> list[str]:
    errors: list[str] = []
    for spec in TRACKED_FLIGHTS:
        entry = hist["flights"].get(spec["code"])
        if not entry:
            continue
        recs = entry.get("records", [])
        pending = [r for r in recs if r.get("modelAirMin") is None and r.get("date")]
        if not pending:
            continue
        orig = STATION_BY_ICAO[spec["origin"]]
        dest = STATION_BY_ICAO[spec["dest"]]
        is_pac = spec["origin"] == "RCTP" or spec["dest"] == "RCTP"
        corridors = (
            [(0, "大圓北線"), (7, "中太平洋線 (-7°)"), (13, "PACOTS 噴流南線 (-13°)")]
            if is_pac
            else [(0, "標準大圓航線"), (3, "偏南噴流走廊 (-3°)")]
        )
        tracks = [build_candidate_track(orig, dest, 8, sh, lb) for sh, lb in corridors]
        all_segs = [s for tr in tracks for s in tr["segs"]]
        lats = ",".join(f"{s['mid_lat']:.2f}" for s in all_segs)
        lons = ",".join(f"{s['mid_lon']:.2f}" for s in all_segs)
        url = (
            f"https://api.open-meteo.com/v1/gfs?latitude={lats}&longitude={lons}"
            "&hourly=wind_speed_250hPa,wind_direction_250hPa,wind_speed_200hPa,wind_direction_200hPa"
            "&wind_speed_unit=kn&past_days=7&forecast_days=1&timezone=UTC"
        )
        try:
            arr = json.loads(http_get(url))
            pts = arr if isinstance(arr, list) else [arr]
            times = pts[0]["hourly"]["time"]
            time_idx = {t: i for i, t in enumerate(times)}
            min_date, max_date = times[0][:10], times[-1][:10]

            for r in pending:
                d_str = r["date"]
                if not (min_date <= d_str <= max_date):
                    continue
                base_dt = dt.datetime.strptime(d_str, "%Y-%m-%d").replace(tzinfo=dt.timezone.utc) + dt.timedelta(
                    hours=spec["dep_hour_utc"]
                )
                best = None
                for ti, tr in enumerate(tracks):
                    tr_pts = pts[ti * 8 : (ti + 1) * 8]
                    airway_factor = 1.018 if tr["shift"] > 0 else spec["detour"]
                    for lv in ("250hPa", "200hPa"):
                        el = 0.25
                        cr = 0.0
                        tail_sum = 0.0
                        for si, seg in enumerate(tr["segs"]):
                            t_sample = base_dt + dt.timedelta(hours=el)
                            t_round = t_sample.replace(minute=0, second=0, microsecond=0)
                            if t_sample.minute >= 30:
                                t_round += dt.timedelta(hours=1)
                            iso_h = t_round.strftime("%Y-%m-%dT%H:00")
                            idx = time_idx.get(iso_h, 0 if iso_h < times[0] else len(times) - 1)
                            h = tr_pts[si]["hourly"]
                            w_spd = float(h[f"wind_speed_{lv}"][idx] or 0.0)
                            w_to = (float(h[f"wind_direction_{lv}"][idx] or 0.0) + 180.0) % 360.0
                            rel = (w_to - seg["brg"]) * RAD
                            wp = w_spd * math.cos(rel)
                            wc = w_spd * math.sin(rel)
                            v_gs = max(220.0, math.sqrt(max(spec["tas_kt"] ** 2 - wc * wc, 20000.0)) + wp)
                            seg_hr = (seg["nm"] * airway_factor) / v_gs
                            cr += seg_hr
                            el += seg_hr
                            tail_sum += wp
                        air_min = round(cr * 60.0 + spec["terminal_min"], 1)
                        cand = {
                            "modelAirMin": air_min,
                            "modelLevel": "FL390" if lv == "200hPa" else "FL340",
                            "modelTrack": tr["label"],
                            "avgTailKt": round(tail_sum / 8.0, 1),
                        }
                        if best is None or cand["modelAirMin"] < best["modelAirMin"]:
                            best = cand
                if best:
                    r["modelAirMin"] = best["modelAirMin"]
                    r["modelLevel"] = best["modelLevel"]
                    r["modelTrack"] = best["modelTrack"]
                    r["avgTailKt"] = best["avgTailKt"]
                    r["residualMin"] = round(float(r["airMin"]) - best["modelAirMin"], 1)
        except Exception as exc:
            errors.append(f"GFS backfill {spec['code']} error: {exc}")
    return errors


def load_existing_history() -> dict:
    if HISTORY_OUT.exists():
        try:
            return json.loads(HISTORY_OUT.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {
        "schemaVersion": 2,
        "updatedAtUtc": None,
        "aeroApiEnabled": False,
        "lastAeroApiSyncUtc": None,
        "aviationstackEnabled": False,
        "lastAviationstackSyncUtc": None,
        "flights": {},
    }


def ensure_history_baselines(hist: dict) -> dict:
    hist["schemaVersion"] = 2
    flights_map = hist.setdefault("flights", {})
    for spec in TRACKED_FLIGHTS:
        entry = flights_map.setdefault(
            spec["code"],
            {
                "code": spec["code"],
                "ident": spec["ident"],
                "origin": spec["origin"],
                "dest": spec["dest"],
                "aircraft": spec["aircraft"],
                "schedBlockMin": spec["sched_block_min"],
                "baselineAirMin": spec["baseline_air_min"],
                "baselineAirRangeMin": spec["baseline_air_range"],
                "baselineBlockRangeMin": spec["baseline_block_range"],
                "baselineSource": spec["baseline_source"],
                "records": [],
            },
        )
        entry["ident"] = spec["ident"]
        entry["origin"] = spec["origin"]
        entry["dest"] = spec["dest"]
        entry["aircraft"] = spec["aircraft"]
        entry["schedBlockMin"] = spec["sched_block_min"]
        entry["baselineAirMin"] = spec["baseline_air_min"]
        entry["baselineAirRangeMin"] = spec["baseline_air_range"]
        entry["baselineBlockRangeMin"] = spec["baseline_block_range"]
        entry["baselineSource"] = spec["baseline_source"]
        entry.setdefault("records", [])
    return hist


def merge_records(existing: list[dict], incoming: list[dict]) -> list[dict]:
    """Append-only deduplicated merge keyed by date (preserving stored GFS backtest fields)."""
    by_key: dict[str, dict] = {}
    for r in existing:
        key = r.get("date") or r.get("id")
        if key:
            by_key[key] = dict(r)
    for r in incoming:
        key = r.get("date") or r.get("id")
        if not key:
            continue
        if key in by_key:
            merged = dict(by_key[key])
            # Preserve existing GFS backtest fields if new record doesn't carry them
            for k, v in r.items():
                if v is not None:
                    merged[k] = v
            by_key[key] = merged
        else:
            by_key[key] = dict(r)
    return sorted(by_key.values(), key=lambda x: (x.get("date", ""), x.get("depUtc", "")), reverse=True)


def iso_to_dt(s: str | None) -> dt.datetime | None:
    if not s:
        return None
    try:
        return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
    except Exception:
        return None


def maybe_sync_flightaware(hist: dict, now_utc: dt.datetime) -> list[str]:
    api_key = os.environ.get("FLIGHTAWARE_API_KEY", "").strip()
    errors: list[str] = []
    if not api_key:
        hist["aeroApiEnabled"] = False
        return errors

    hist["aeroApiEnabled"] = True
    force = os.environ.get("FORCE_AEROAPI", "").strip() == "1"
    last_sync = iso_to_dt(hist.get("lastAeroApiSyncUtc"))
    if not force and last_sync and (now_utc - last_sync).total_seconds() < 10 * 3600:
        return errors

    for spec in TRACKED_FLIGHTS:
        ident = spec["ident"]
        url = f"https://aeroapi.flightaware.com/aeroapi/flights/{urllib.parse.quote(ident)}?max_pages=1"
        try:
            raw = http_get(url, headers={"x-apikey": api_key})
            payload = json.loads(raw)
            entry = hist["flights"][spec["code"]]
            new_recs = []
            for fl in payload.get("flights", []):
                actual_off = fl.get("actual_off")
                actual_on = fl.get("actual_on")
                if not actual_off or not actual_on:
                    continue
                t_off, t_on = iso_to_dt(actual_off), iso_to_dt(actual_on)
                if not t_off or not t_on or t_on <= t_off:
                    continue
                air_min = round((t_on - t_off).total_seconds() / 60.0)
                if air_min < 120 or air_min > 1200:
                    continue
                t_out, t_in = iso_to_dt(fl.get("actual_out")), iso_to_dt(fl.get("actual_in"))
                block_min = round((t_in - t_out).total_seconds() / 60.0) if (t_out and t_in and t_in > t_out) else None
                fid = fl.get("fa_flight_id") or f"{ident}-{actual_off[:10]}"
                new_recs.append(
                    {
                        "id": fid,
                        "depUtc": actual_off,
                        "arrUtc": actual_on,
                        "date": actual_off[:10],
                        "airMin": air_min,
                        "blockMin": block_min,
                        "arrDelayMin": round(fl["arrival_delay"] / 60.0)
                        if isinstance(fl.get("arrival_delay"), (int, float))
                        else None,
                        "routeDistNm": fl.get("route_distance"),
                        "aircraft": fl.get("aircraft_type") or spec["aircraft"],
                        "source": "FlightAware AeroAPI",
                    }
                )
            # Permanent append-only merge (no 14-flight truncation!)
            entry["records"] = merge_records(entry.get("records", []), new_recs)
        except urllib.error.HTTPError as exc:
            errors.append(f"AeroAPI {ident} HTTP {exc.code}")
        except Exception as exc:
            errors.append(f"AeroAPI {ident} error: {exc}")

    hist["lastAeroApiSyncUtc"] = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    return errors


def maybe_sync_aviationstack(hist: dict, now_utc: dt.datetime) -> list[str]:
    """Optional zero-credit-card fallback using Aviationstack Free Tier (100 req/month).
    Tracks the 4 primary China Airlines group flights (CI022, CI031, AS 305, DL347),
    throttled to once every 30 hours (~96 req/month max, safely under 100/month cap).
    """
    api_key = os.environ.get("AVIATIONSTACK_API_KEY", "").strip()
    errors: list[str] = []
    if not api_key:
        hist["aviationstackEnabled"] = False
        return errors

    hist["aviationstackEnabled"] = True
    force = os.environ.get("FORCE_FLIGHT_SYNC", "").strip() == "1"
    last_sync = iso_to_dt(hist.get("lastAviationstackSyncUtc"))
    if not force and last_sync and (now_utc - last_sync).total_seconds() < 30 * 3600:
        return errors

    primary_codes = ["CI022", "CI031", "AS 305", "DL347"]
    iata_map = {"CI022": "CI22", "CI031": "CI31", "AS 305": "AS305", "DL347": "DL347"}

    for code in primary_codes:
        iata = iata_map[code]
        spec = SPEC_BY_CODE[code]
        # Free tier uses http://api.aviationstack.com/v1/flights (server-side in Actions, never exposed in browser)
        url = (
            "http://api.aviationstack.com/v1/flights?"
            + urllib.parse.urlencode({"access_key": api_key, "flight_iata": iata, "flight_status": "landed", "limit": 10})
        )
        try:
            raw = http_get(url)
            payload = json.loads(raw)
            if payload.get("error"):
                errors.append(f"Aviationstack {iata}: {payload['error'].get('message', payload['error'])}")
                continue
            entry = hist["flights"][code]
            new_recs = []
            for fl in payload.get("data", []) or []:
                dep = fl.get("departure") or {}
                arr = fl.get("arrival") or {}
                dep_s = dep.get("actual_runway") or dep.get("actual")
                arr_s = arr.get("actual_runway") or arr.get("actual")
                t_off, t_on = iso_to_dt(dep_s), iso_to_dt(arr_s)
                if not t_off or not t_on or t_on <= t_off:
                    continue
                air_min = round((t_on - t_off).total_seconds() / 60.0)
                if air_min < 120 or air_min > 1200:
                    continue
                fdate = (fl.get("flight_date") or dep_s[:10])[:10]
                new_recs.append(
                    {
                        "id": f"AVS-{iata}-{fdate}",
                        "depUtc": t_off.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                        "arrUtc": t_on.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                        "date": fdate,
                        "airMin": air_min,
                        "arrDelayMin": arr.get("delay") if isinstance(arr.get("delay"), (int, float)) else None,
                        "aircraft": (fl.get("aircraft") or {}).get("iata") or spec["aircraft"],
                        "source": "Aviationstack",
                    }
                )
            entry["records"] = merge_records(entry.get("records", []), new_recs)
        except Exception as exc:
            errors.append(f"Aviationstack {iata} error: {exc}")

    hist["lastAviationstackSyncUtc"] = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description="Update aviation weather & append-only flight history.")
    parser.add_argument(
        "--add",
        nargs="+",
        action="append",
        metavar=("CODE", "ARG"),
        help="Append a flight record: --add CODE YYYY-MM-DD AIR_TIME [SOURCE] [AIRCRAFT]",
    )
    parser.add_argument("--skip-wx", action="store_true", help="Only update/backfill flight-history.json")
    args = parser.parse_args()

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    now_utc = dt.datetime.now(dt.timezone.utc)
    now_iso = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")

    hist = ensure_history_baselines(load_existing_history())

    if args.add:
        for item in args.add:
            if len(item) < 3:
                print(f"Skipping invalid --add {item}: need CODE DATE AIR_TIME", file=sys.stderr)
                continue
            code, d_str, dur_str = item[0], item[1], item[2]
            src = item[3] if len(item) >= 4 else "Flightradar24"
            ac = item[4] if len(item) >= 5 else SPEC_BY_CODE.get(code, {}).get("aircraft", "")
            air_min = parse_duration_min(dur_str)
            if code not in hist["flights"] or not air_min:
                print(f"Skipping unknown flight or bad duration: {item}", file=sys.stderr)
                continue
            rec = {
                "id": f"REC-{code.replace(' ', '')}-{d_str}",
                "date": d_str,
                "airMin": air_min,
                "aircraft": ac,
                "source": src,
            }
            hist["flights"][code]["records"] = merge_records(hist["flights"][code].get("records", []), [rec])

    fa_err = maybe_sync_flightaware(hist, now_utc)
    avs_err = maybe_sync_aviationstack(hist, now_utc)
    gfs_err = backfill_gfs_models(hist)
    hist["updatedAtUtc"] = now_iso

    HISTORY_OUT.write_text(json.dumps(hist, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    total_recs = sum(len(v.get("records", [])) for v in hist["flights"].values())
    backfilled = sum(
        1 for v in hist["flights"].values() for r in v.get("records", []) if r.get("modelAirMin") is not None
    )

    if not args.skip_wx:
        awc_data, awc_err = fetch_awc_metar_taf()
        faa_data, faa_err = fetch_faa_nas()
        aviation_payload = {
            "schemaVersion": 1,
            "updatedAtUtc": now_iso,
            "sources": {
                "awc": "https://aviationweather.gov/api/data/metar",
                "faa": "https://nasstatus.faa.gov/api/airport-status-information",
            },
            "stations": [{k: v for k, v in s.items() if k not in ("lat", "lon")} for s in STATIONS],
            "metarTaf": awc_data,
            "faaNas": faa_data,
            "errors": awc_err + faa_err + fa_err + avs_err + gfs_err,
        }
        AVIATION_OUT.write_text(json.dumps(aviation_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(
            f"Wrote aviation.json ({len(awc_data)}/{len(STATIONS)} AWC, FAA={faa_data.get('nationalCount')}) "
            f"& flight-history.json ({total_recs} records, {backfilled} GFS-backfilled, "
            f"AeroAPI={'ON' if hist['aeroApiEnabled'] else 'OFF'}, "
            f"Aviationstack={'ON' if hist.get('aviationstackEnabled') else 'OFF'})"
        )
        if aviation_payload["errors"]:
            print("Warnings:", "; ".join(aviation_payload["errors"]), file=sys.stderr)
    else:
        print(f"Updated flight-history.json ({total_recs} records, {backfilled} GFS-backfilled)")
        if fa_err + avs_err + gfs_err:
            print("Warnings:", "; ".join(fa_err + avs_err + gfs_err), file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
