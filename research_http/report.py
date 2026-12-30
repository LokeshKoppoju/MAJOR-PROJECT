"""python -m research.report EXPERIMENT_DIR... : merge runs.csv files into one summary.

Refuses to merge runs made with different models or code.
"""
import csv
import json
import sys
from pathlib import Path

from .metrics import paired_difference, summarise

NUMERIC = ('latency_ms', 'tool_calls', 'model_calls', 'agent_calls', 'retries', 'input_tokens',
           'output_tokens', 'safety_violations', 'booking_conflicts', 'run')


def load(folders):
    rows, keys, manifests = [], set(), []
    for folder in map(Path, folders):
        manifest = json.loads((folder / 'manifest.json').read_text())
        manifests.append(manifest)
        with (folder / 'runs.csv').open(newline='') as source:
            for row in csv.DictReader(source):
                row['success'] = row['success'] == 'True'
                row['recoverable_fault'] = row['recoverable_fault'] == 'True'
                for name in NUMERIC:
                    row[name] = float(row[name])
                key = (row['architecture'], row['scenario'], row['run'])
                if key in keys:
                    raise SystemExit(f'duplicate run {key}: merge would count it twice')
                keys.add(key)
                rows.append(row)
    if len({(m['model'], m['code_sha256'], m['seed']) for m in manifests}) != 1:
        raise SystemExit('experiments differ in model, code or seed and cannot be merged')
    return rows, manifests


def main():
    rows, manifests = load(sys.argv[1:])
    names = sorted({r['architecture'] for r in rows})
    summary = {'model': manifests[0]['model'], 'publishable_model_results': manifests[0]['publishable_model_results'],
               'by_architecture': summarise(rows),
               'paired_C_adaptive_minus': {o: {k: paired_difference(rows, 'C_adaptive', o, k)
                                               for k in ('success', 'latency_ms', 'availability_accuracy', 'recommendation_quality')} for o in names if o != 'C_adaptive'},
               'failures': [[r['architecture'], r['scenario'], r['run'], r['failure_reasons']]
                            for r in rows if not r['success']]}
    print(json.dumps(summary, indent=2))


if __name__ == '__main__':
    main()
