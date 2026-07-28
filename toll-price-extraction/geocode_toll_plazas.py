"""
Geocode toll plaza names using Google Places Text Search (Legacy) API.

Input:  CSV with column 'master_final_name'
Output: Same CSV enriched with:
  - google_display_name
  - google_address
  - expressway_road_name (from Place Details address_components 'route')
  - latitude
  - longitude
"""

import csv
import os
import time
import requests

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# Load API key from .env
ENV_PATH = os.path.join(BASE_DIR, "..", "internal input data", ".env")
if os.path.exists(ENV_PATH):
    with open(ENV_PATH) as _f:
        for _line in _f:
            _line = _line.strip()
            if _line and "=" in _line and not _line.startswith("#"):
                _k, _v = _line.split("=", 1)
                os.environ.setdefault(_k.strip(), _v.strip())

API_KEY = os.environ.get("GOOGLE_MAPS_API_KEY", "")
if not API_KEY:
    raise RuntimeError("GOOGLE_MAPS_API_KEY not set. Add it to 'internal input data/.env'")

INPUT_CSV = os.path.join(BASE_DIR, "data", "Vendor Fleet Fastag  and toll slips OCR Tolls name  - get lat longs.csv")
OUTPUT_CSV = os.path.join(BASE_DIR, "data", "Vendor Fleet Fastag  and toll slips OCR Tolls name  - geocoded.csv")

TEXT_SEARCH_URL = "https://maps.googleapis.com/maps/api/place/textsearch/json"
DETAILS_URL = "https://maps.googleapis.com/maps/api/place/details/json"


def text_search(query):
    """Search for a toll plaza. Returns first result dict or None."""
    params = {
        "query": query,
        "key": API_KEY,
        "region": "in",
    }
    try:
        resp = requests.get(TEXT_SEARCH_URL, params=params, timeout=10)
        data = resp.json()
    except Exception as e:
        print(f"    ERROR: {e}")
        return None

    if data.get("status") != "OK":
        return None

    results = data.get("results", [])
    if not results:
        return None

    return results[0]


def get_place_details(place_id):
    """Get place details to extract route/road name from address_components."""
    params = {
        "place_id": place_id,
        "fields": "address_components",
        "key": API_KEY,
    }
    try:
        resp = requests.get(DETAILS_URL, params=params, timeout=10)
        data = resp.json()
    except Exception:
        return ""

    if data.get("status") != "OK":
        return ""

    result = data.get("result", {})
    for comp in result.get("address_components", []):
        types = comp.get("types", [])
        if "route" in types:
            return comp.get("long_name", "")

    return ""


def main():
    print("=" * 60)
    print("  GEOCODE TOLL PLAZAS — Google Places API (Legacy)")
    print("=" * 60)

    # Read input
    rows = []
    with open(INPUT_CSV, "r", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            rows.append(row)

    print(f"\n  Input: {len(rows)} toll plazas to geocode")
    print()

    results = []
    for i, row in enumerate(rows):
        name = row.get("master_final_name", "").strip().strip('"')
        if not name:
            results.append({
                "master_final_name": name,
                "google_display_name": "",
                "google_address": "",
                "expressway_road_name": "",
                "latitude": "",
                "longitude": "",
            })
            continue

        query = f"{name} toll plaza India"
        print(f"  [{i+1}/{len(rows)}] {name[:50]}...", end="", flush=True)

        place = text_search(query)

        if place:
            display_name = place.get("name", "")
            address = place.get("formatted_address", "")
            loc = place.get("geometry", {}).get("location", {})
            lat = loc.get("lat", "")
            lng = loc.get("lng", "")
            place_id = place.get("place_id", "")

            # Get road/expressway name from details
            road_name = ""
            if place_id:
                road_name = get_place_details(place_id)
                time.sleep(0.1)

            print(f" ✓ {display_name[:35]} | {road_name or '-'}")
            results.append({
                "master_final_name": name,
                "google_display_name": display_name,
                "google_address": address,
                "expressway_road_name": road_name,
                "latitude": lat,
                "longitude": lng,
            })
        else:
            print(f" ✗ No results")
            results.append({
                "master_final_name": name,
                "google_display_name": "",
                "google_address": "",
                "expressway_road_name": "",
                "latitude": "",
                "longitude": "",
            })

        time.sleep(0.15)

    # Write output
    fieldnames = ["master_final_name", "google_display_name", "google_address",
                  "expressway_road_name", "latitude", "longitude"]

    with open(OUTPUT_CSV, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for r in results:
            writer.writerow(r)

    print(f"\n  ✓ Output written to: {OUTPUT_CSV}")
    found = sum(1 for r in results if r.get("latitude"))
    print(f"  Found: {found}/{len(results)}")
    print(f"  Not found: {len(results) - found}/{len(results)}")


if __name__ == "__main__":
    main()
