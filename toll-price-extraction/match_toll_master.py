"""
Toll Plaza Matching — Match extracted toll names against toll_master_cleaned.csv

Matching strategy (3 tiers):
1. Exact match on plaza_code (highest confidence)
2. Exact normalized name match against 4 name columns (final_name, toll_name_backend, alias_toll_name, toll_alias_name_backend)
3. Fuzzy match (token_sort_ratio ≥ 85) against all name variants

Output: output/toll_plaza_matching.csv with columns:
  our_toll_name, our_plaza_code, match_method, match_score,
  master_final_name, master_plaza_code, master_toll_lat, master_toll_lng,
  master_state, matched_variant

Usage:
    python match_toll_master.py
    python match_toll_master.py --threshold 80   # lower fuzzy threshold
"""

import argparse
import json
import os
import re
import sys

import pandas as pd
from thefuzz import fuzz, process

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from toll_lib import normalize_plaza_code, normalise, normalise_compact


def is_junk_name(name: str) -> bool:
    """Detect junk toll names — transaction IDs, RRNs, slash-separated numbers, etc."""
    if not name:
        return False
    # Mostly digits, slashes, and very few letters
    stripped = name.replace('/', '').replace('-', '').replace(' ', '')
    digit_ratio = sum(c.isdigit() for c in stripped) / max(len(stripped), 1)
    if digit_ratio > 0.7 and len(name) > 15:
        return True
    # Starts with patterns like 'Y0/', '00100', 'CHRGBCK', '01000', '40001B'
    if re.match(r'^[A-Z]?\d{1,2}/', name):
        return True
    if re.match(r'^(CHRGBCK|01000|40001|01[A-Z]|536|01M|01I|01C)', name, re.IGNORECASE):
        return True
    # Long strings of digits/slashes with no spaces
    if '/' in name and name.count('/') > 3:
        return True
    return False


def normalize_name(name: str) -> str:
    """Use toll_lib normalise() for proper name matching — splits camelCase, strips
    stop words (toll, plaza, checkpoint, etc.), uppercases."""
    return normalise(name)


def load_master(master_path: str) -> tuple[list[dict], dict, dict]:
    """
    Load toll master CSV and build lookup structures.
    Returns: (master_entries, name_to_master, code_to_master)
    """
    master = pd.read_csv(master_path)
    print(f"Toll master: {len(master)} plazas")

    master_entries = []

    for _, row in master.iterrows():
        names = set()

        # Collect all name variants from 4 columns
        if pd.notna(row.get('final_name', '')):
            names.add(str(row['final_name']).strip())

        if pd.notna(row.get('toll_name_backend', '')):
            names.add(str(row['toll_name_backend']).strip())

        if pd.notna(row.get('alias_toll_name', '')):
            for alias in str(row['alias_toll_name']).split('|'):
                alias = alias.strip()
                if alias:
                    names.add(alias)

        if pd.notna(row.get('toll_alias_name_backend', '')):
            for alias in str(row['toll_alias_name_backend']).split('|'):
                alias = alias.strip()
                if alias:
                    names.add(alias)

        try:
            plaza_code = normalize_plaza_code(row['plaza_code']) or ''
        except (ValueError, TypeError):
            plaza_code = ''

        master_entries.append({
            'dlv_id': row['dlv_id'],
            'final_name': row.get('final_name', ''),
            'plaza_code': plaza_code,
            'toll_lat': row.get('toll_lat', ''),
            'toll_lng': row.get('toll_lng', ''),
            'state': row.get('state', ''),
            'all_names': names,
        })

    # Build normalized name → master entry lookup
    name_to_master = {}
    compact_to_master = {}  # normalise_compact key → master_entry
    for entry in master_entries:
        for name in entry['all_names']:
            norm = normalize_name(name)
            if norm:
                name_to_master[norm] = entry
            compact = normalise_compact(name)
            if compact:
                compact_to_master[compact] = entry

    # Build plaza code → master entry lookup (using normalized 6-digit codes)
    code_to_master = {}
    for entry in master_entries:
        if entry['plaza_code']:
            code_to_master[entry['plaza_code']] = entry

    print(f"  Name variants (normalised): {len(name_to_master)}")
    print(f"  Name variants (compact): {len(compact_to_master)}")
    print(f"  Plaza codes: {len(code_to_master)}")

    return master_entries, name_to_master, compact_to_master, code_to_master


def load_our_toll_names(txn_log_path: str) -> dict[str, str]:
    """Load unique toll plaza names and their codes from our JSONL log."""
    toll_names = {}  # name → plaza_code
    with open(txn_log_path, 'r') as f:
        for line in f:
            if line.strip():
                row = json.loads(line)
                name = row.get('toll_plaza_name', '').strip()
                code = row.get('toll_plaza_code', '').strip()
                if name and name not in toll_names:
                    toll_names[name] = code
                elif name and code and not toll_names.get(name):
                    toll_names[name] = code

    print(f"Unique toll plaza names in our data: {len(toll_names)}")
    return toll_names


def match_tolls(toll_names: dict, name_to_master: dict, compact_to_master: dict, code_to_master: dict, threshold: int = 85) -> pd.DataFrame:
    """Run 4-tier matching and return results DataFrame."""
    results = []
    matched_by_code = 0
    matched_by_exact_name = 0
    matched_by_compact = 0
    matched_by_fuzzy = 0
    unmatched = 0

    all_master_names = list(name_to_master.keys())

    for i, (our_name, our_code) in enumerate(toll_names.items()):
        match_entry = None
        match_method = ''
        match_score = 100
        matched_master_variant = ''

        # Normalize our plaza code using toll_lib
        our_code_normalized = normalize_plaza_code(our_code) if our_code else None

        # Tier 1: Plaza code match (normalized 6-digit codes)
        if our_code_normalized and our_code_normalized in code_to_master:
            match_entry = code_to_master[our_code_normalized]
            match_method = 'plaza_code'
            matched_by_code += 1
        else:
            # Tier 2: Exact normalized name match (toll_lib.normalise — strips stop words, splits camelCase)
            our_norm = normalize_name(our_name)
            if our_norm and our_norm in name_to_master:
                match_entry = name_to_master[our_norm]
                match_method = 'exact_name'
                matched_by_exact_name += 1
            else:
                # Tier 2b: Compact name match (no spaces, stripped suffixes)
                our_compact = normalise_compact(our_name)
                if our_compact and our_compact in compact_to_master:
                    match_entry = compact_to_master[our_compact]
                    match_method = 'compact_name'
                    matched_by_compact += 1
                else:
                    # Tier 3: Fuzzy match (token_set_ratio >= threshold)
                    if our_norm:
                        best_match = process.extractOne(our_norm, all_master_names, scorer=fuzz.token_set_ratio)
                    else:
                        best_match = None
                    if best_match and best_match[1] >= threshold:
                        match_entry = name_to_master[best_match[0]]
                        match_method = 'fuzzy'
                        match_score = best_match[1]
                        matched_master_variant = best_match[0]
                        matched_by_fuzzy += 1
                    else:
                        unmatched += 1
                        match_score = 0
                        if best_match:
                            matched_master_variant = f"{best_match[0]} (score:{best_match[1]})"

        results.append({
            'our_toll_name': our_name,
            'our_plaza_code': our_code,
            'is_junk': is_junk_name(our_name),
            'match_method': match_method,
            'match_score': match_score,
            'master_final_name': match_entry['final_name'] if match_entry else '',
            'master_plaza_code': match_entry['plaza_code'] if match_entry else '',
            'master_toll_lat': match_entry['toll_lat'] if match_entry else '',
            'master_toll_lng': match_entry['toll_lng'] if match_entry else '',
            'master_state': match_entry['state'] if match_entry else '',
            'matched_variant': matched_master_variant,
        })

        if (i + 1) % 500 == 0:
            print(f"  [{i+1}/{len(toll_names)}] code:{matched_by_code} exact:{matched_by_exact_name} compact:{matched_by_compact} fuzzy:{matched_by_fuzzy} unmatched:{unmatched}")

    print(f"\nMatching Results:")
    print(f"  By plaza_code: {matched_by_code}")
    print(f"  By exact name: {matched_by_exact_name}")
    print(f"  By compact name: {matched_by_compact}")
    print(f"  By fuzzy (>={threshold}): {matched_by_fuzzy}")
    print(f"  Unmatched: {unmatched}")
    print(f"  Total: {len(results)}")
    total_matched = matched_by_code + matched_by_exact_name + matched_by_compact + matched_by_fuzzy
    print(f"  Match rate: {total_matched / len(results) * 100:.1f}%")

    return pd.DataFrame(results)


def main():
    parser = argparse.ArgumentParser(description="Match extracted toll plazas against toll_master_cleaned")
    parser.add_argument("--threshold", type=int, default=85, help="Fuzzy match threshold (default: 85)")
    parser.add_argument("--master", default="data/toll_master.csv", help="Path to toll master CSV")
    parser.add_argument("--log", default="output/transactions_log.jsonl", help="Path to transactions JSONL")
    parser.add_argument("--output", default="output/toll_plaza_matching.csv", help="Output CSV path")
    args = parser.parse_args()

    base_dir = os.path.dirname(os.path.abspath(__file__))
    master_path = os.path.join(base_dir, args.master)
    txn_log_path = os.path.join(base_dir, args.log)
    output_path = os.path.join(base_dir, args.output)

    # Load data
    _, name_to_master, compact_to_master, code_to_master = load_master(master_path)
    toll_names = load_our_toll_names(txn_log_path)

    # Match
    df_results = match_tolls(toll_names, name_to_master, compact_to_master, code_to_master, threshold=args.threshold)

    # Save
    df_results.to_csv(output_path, index=False)
    print(f"\nSaved to: {output_path}")


if __name__ == "__main__":
    main()
