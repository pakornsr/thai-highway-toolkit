#!/usr/bin/env python3
"""Sum reviewed, non-overlapping rectangular H/S candidates from UTF-8 CSV.
Columns: id,class,length_low_m,length_high_m,width_low_m,width_high_m.
Optional --depth-m is a user-supplied scenario, never inferred from images.
"""
import argparse
import csv
import json
import math


def summarize(rows, depth=None):
    totals = {c: {'count': 0, 'area_low_m2': 0., 'area_high_m2': 0.} for c in ('H', 'S')}
    skipped = {'N': 0, 'U': 0, 'UNREVIEWED': 0}
    seen = set()
    for row in rows:
        key = row['id'].strip()
        if not key or key in seen:
            raise ValueError('Missing or duplicate id: ' + key)
        seen.add(key)
        c = (row.get('class') or '').strip().upper()
        if c == '':
            skipped['UNREVIEWED'] += 1
            continue
        if c not in ('N', 'S', 'H', 'U'):
            raise ValueError('Invalid class: ' + c)
        if c in ('N', 'U'):
            skipped[c] += 1
            continue
        dims = [float(row[k]) for k in ('length_low_m', 'length_high_m', 'width_low_m', 'width_high_m')]
        if any(not math.isfinite(x) or x <= 0 for x in dims):
            raise ValueError('Dimensions must be finite and positive: ' + key)
        ll, lh, wl, wh = dims
        if ll > lh or wl > wh:
            raise ValueError('Reversed dimension bounds: ' + key)
        t = totals[c]
        t['count'] += 1
        t['area_low_m2'] += ll * wl
        t['area_high_m2'] += lh * wh
    if depth is not None:
        if not math.isfinite(depth) or depth <= 0:
            raise ValueError('Depth must be finite and positive')
        for t in totals.values():
            t['scenario_volume_low_m3'] = t['area_low_m2'] * depth
            t['scenario_volume_high_m3'] = t['area_high_m2'] * depth
    warnings = []
    if skipped['U']:
        warnings.append(f"{skipped['U']} obscured/unreadable segment(s) (U != 0 damage)")
    if skipped['UNREVIEWED']:
        warnings.append(f"{skipped['UNREVIEWED']} unreviewed row(s) left blank")
    return {'classification': 'visual_candidates_only', 'depth_scenario_m': depth,
            'overlap_check': 'must_be_completed_before_input',
            'non_candidate_counts': skipped, 'warnings': warnings, 'totals': totals}


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('csv')
    p.add_argument('--depth-m', type=float)
    args = p.parse_args()
    with open(args.csv, encoding='utf-8-sig', newline='') as f:
        print(json.dumps(summarize(csv.DictReader(f), args.depth_m), ensure_ascii=False, indent=2))
