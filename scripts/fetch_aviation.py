#!/usr/bin/env python3
"""
Fetch official aviation weather (NOAA AWC METAR/TAF), FAA NAS airport status,
and optional FlightAware AeroAPI recent flights (within Personal $5/mo rolling window)
into static JSON files for GitHub Pages.

Zero third-party dependencies (Python 3 standard library only).
"""

from __future__ import annotations

import datetime as dt
import json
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

USER_AGENT = "AIAA27-Aviation-Updater/1.0 (+https://github.com/p46144073-art/AIAA27)"

STATIONS = [
    {"icao": "RCTP", "iata": "TPE", "name": "桃園 TPE", "tz": "Asia/Taipei", "faa": False},
    {"icao": "KSEA", "iata": "SEA", "name": "西雅圖 SEA", "tz": "America/Los_Angeles", "faa": True},
    {"icao": "KMIA", "iata": "MIA", "name": "邁阿密 MIA", "tz": "America/New_York", "faa": True},
    {"icao": "KMCO", "iata": "MCO", "name": "奧蘭多 MCO", "tz": "America/New_York", "faa": True},
    {"icao": "CYVR", "iata": "YVR", "name": "溫哥華 YVR", "tz": "America/Vancouver", "faa": False},
    {"icao": "KSFO", "iata": "SFO", "name": "舊金山 SFO", "tz": "America/Los_Angeles", "faa": True},
]

TRACKED_FLIGHTS = [
    {
        "code": "CI022",
        "ident": "CAL22",
        "origin": "RCTP",
        "dest": "KSEA",
        "aircraft": "A359",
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
        "sched_block_min": 855,
        "baseline_air_min": 825,
        "baseline_air_range": [795, 860],
        "baseline_block_range": [835, 885],
        "baseline_source": "SFO–TPE 西向冬季強逆風基準（大圓 5,612 nm）",
    },
]


def http_get(url: str, headers: dict[str, str] | None = None, timeout: int = 20) -> str:
    req_headers = {"User-Agent": USER_AGENT}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, headers=req_headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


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
    tokens = re.findall(r"\b[+-]?(?:VC)?(?:MI|PR|BC|DR|BL|SH|TS|FZ)?(?:DZ|RA|SN|SG|IC|PL|GR|GS|BR|FG|FU|VA|DU|SA|HZ|PO|SQ|FC|SS|DS)+\b", raw_taf)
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
        upd = root.findtext("Update_Time")
        result["updateTime"] = upd

        def add_event(arpt: str, kind: str, reason: str, detail: str) -> None:
            result["nationalCount"] += 1
            code = (arpt or "").strip().upper()
            if code in result["airports"]:
                result["airports"][code].append(
                    {"type": kind, "reason": reason.strip(), "detail": detail.strip()}
                )

        for gs in root.findall(".//Ground_Stop_List/Program"):
            add_event(
                gs.findtext("ARPT", ""),
                "Ground Stop",
                gs.findtext("Reason", ""),
                f"End: {gs.findtext('End_Time', 'TBD')}",
            )
        for gd in root.findall(".//Ground_Delay_List/Ground_Delay"):
            add_event(
                gd.findtext("ARPT", ""),
                "Ground Delay",
                gd.findtext("Reason", ""),
                f"Avg {gd.findtext('Avg', '?')} / Max {gd.findtext('Max', '?')}",
            )
        for dl in root.findall(".//Arrival_Departure_Delay_List/Delay"):
            arr = dl.find("Arrival_Departure")
            direction = arr.attrib.get("Type", "") if arr is not None else ""
            mn = arr.findtext("Min", "") if arr is not None else ""
            mx = arr.findtext("Max", "") if arr is not None else ""
            trend = arr.findtext("Trend", "") if arr is not None else ""
            add_event(
                dl.findtext("ARPT", ""),
                f"{direction} Delay".strip(),
                dl.findtext("Reason", ""),
                f"{mn}–{mx} ({trend})".strip(),
            )
        for cl in root.findall(".//Airport_Closure_List/Airport"):
            add_event(
                cl.findtext("ARPT", ""),
                "Airport Closure",
                cl.findtext("Reason", ""),
                f"{cl.findtext('Start', '')} → {cl.findtext('Reopen', '')}",
            )
    except Exception as exc:
        errors.append(f"FAA NAS fetch error: {exc}")
    return result, errors


def load_existing_history() -> dict:
    if HISTORY_OUT.exists():
        try:
            return json.loads(HISTORY_OUT.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {
        "schemaVersion": 1,
        "updatedAtUtc": None,
        "aeroApiEnabled": False,
        "lastAeroApiSyncUtc": None,
        "flights": {},
    }


def ensure_history_baselines(hist: dict) -> dict:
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
        # Keep baseline metadata synced while preserving accumulated records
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
    # Throttle AeroAPI calls to at most once every 10 hours unless FORCE_AEROAPI=1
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
            flights = payload.get("flights", [])
            entry = hist["flights"][spec["code"]]
            by_id = {r.get("id"): r for r in entry.get("records", []) if r.get("id")}
            for fl in flights:
                actual_off = fl.get("actual_off")
                actual_on = fl.get("actual_on")
                if not actual_off or not actual_on:
                    continue
                t_off = iso_to_dt(actual_off)
                t_on = iso_to_dt(actual_on)
                if not t_off or not t_on or t_on <= t_off:
                    continue
                air_min = round((t_on - t_off).total_seconds() / 60.0)
                if air_min < 120 or air_min > 1200:
                    continue
                t_out = iso_to_dt(fl.get("actual_out"))
                t_in = iso_to_dt(fl.get("actual_in"))
                block_min = (
                    round((t_in - t_out).total_seconds() / 60.0)
                    if (t_out and t_in and t_in > t_out)
                    else None
                )
                fid = fl.get("fa_flight_id") or f"{ident}-{actual_off[:10]}"
                by_id[fid] = {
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
            # Keep newest 14 completed flights sorted descending by depUtc
            merged = sorted(by_id.values(), key=lambda x: x.get("depUtc", ""), reverse=True)[:14]
            entry["records"] = merged
        except urllib.error.HTTPError as exc:
            errors.append(f"AeroAPI {ident} HTTP {exc.code}")
        except Exception as exc:
            errors.append(f"AeroAPI {ident} error: {exc}")

    hist["lastAeroApiSyncUtc"] = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    return errors


def main() -> int:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    now_utc = dt.datetime.now(dt.timezone.utc)
    now_iso = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")

    awc_data, awc_err = fetch_awc_metar_taf()
    faa_data, faa_err = fetch_faa_nas()

    hist = ensure_history_baselines(load_existing_history())
    fa_err = maybe_sync_flightaware(hist, now_utc)
    hist["updatedAtUtc"] = now_iso

    aviation_payload = {
        "schemaVersion": 1,
        "updatedAtUtc": now_iso,
        "sources": {
            "awc": "https://aviationweather.gov/api/data/metar",
            "faa": "https://nasstatus.faa.gov/api/airport-status-information",
        },
        "stations": STATIONS,
        "metarTaf": awc_data,
        "faaNas": faa_data,
        "errors": awc_err + faa_err + fa_err,
    }

    AVIATION_OUT.write_text(
        json.dumps(aviation_payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    HISTORY_OUT.write_text(
        json.dumps(hist, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    print(
        f"Wrote {AVIATION_OUT.relative_to(ROOT)} ({len(awc_data)}/{len(STATIONS)} AWC stations, "
        f"FAA national events={faa_data.get('nationalCount')}) and "
        f"{HISTORY_OUT.relative_to(ROOT)} (AeroAPI={'ON' if hist['aeroApiEnabled'] else 'OFF'})"
    )
    if aviation_payload["errors"]:
        print("Warnings:", "; ".join(aviation_payload["errors"]), file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
