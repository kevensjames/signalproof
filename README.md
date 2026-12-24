# SignalProof

**Fail CI when a CSV quietly changes.**

[![CI](https://github.com/kevensjames/signalproof/actions/workflows/ci.yml/badge.svg)](https://github.com/kevensjames/signalproof/actions/workflows/ci.yml)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-0b172a)](https://www.python.org/)
[![MIT](https://img.shields.io/badge/license-MIT-12d9ff)](LICENSE)

SignalProof turns a CSV into a small, deterministic contract and fails with actionable schema, type, or null-rate drift. It has no runtime dependencies, stores no cell values, and uses clear CI exit codes.

```text
CSV → deterministic baseline → drift check → CI decision
```

## Try it in 30 seconds

```bash
git clone https://github.com/kevensjames/signalproof.git
cd signalproof
python -m pip install -e .

signalproof profile examples/clean.csv --out baseline.json
signalproof check examples/clean.csv --baseline baseline.json
```

```text
SignalProof: PASS — no blocking drift
```

Now check the intentionally drifted example:

```bash
signalproof check examples/drifted.csv --baseline baseline.json
```

```text
SignalProof: FAIL — 4 blocking changes

[SCHEMA] missing column "customer_id"
[SCHEMA] unexpected column "new_flag"
[TYPE] "amount": number -> string
[NULL] "email": 0.00% -> 100.00% (+100.00 pp; max +0.00 pp)
```

Exit codes are stable: `0` clean, `1` drift found, `2` invalid input or baseline.

## What it checks

- Missing and unexpected columns
- Type drift across `boolean`, `integer`, `number`, `date`, `datetime`, and `string`
- Null-rate increases above a configurable absolute tolerance
- Invalid UTF-8, duplicate or blank headers, ragged rows, malformed CSV, and corrupt baselines

SignalProof scans the whole file but retains only counts and inferred types. Baselines exclude timestamps, source paths, samples, and cell values, so identical input produces identical JSON.

## CI usage

Commit the generated baseline, then add these steps to your workflow, after the checkout step:

```yaml
- uses: actions/setup-python@v7
  with:
    python-version: "3.14"
- name: Install SignalProof
  run: python -m pip install "git+https://github.com/kevensjames/signalproof.git@v0.1.0"
- name: Verify CSV contract
  run: signalproof check data/orders.csv --baseline contracts/orders.json
```

Allow up to a five-percentage-point null-rate increase when that is intentional:

```bash
signalproof check data/orders.csv \
  --baseline contracts/orders.json \
  --null-rate-tolerance 0.05
```

Intentional schema or type changes require a reviewed baseline update. Column order and row-count changes do not fail.

## Design choices

- **Reviewable:** deterministic JSON creates meaningful diffs.
- **Private by default:** observed values never enter the baseline or console output.
- **Dependency-light:** the runtime uses only the Python standard library.
- **Automation-ready:** all drift is reported before a stable exit code is returned.

SignalProof is an early open-source release. CSV is the deliberate boundary; additional formats belong here only after real user demand.

## Develop

```bash
python -m unittest discover -s tests -v
```

Issues and focused pull requests are welcome. Please include one small test that proves changed behavior.

## License

[MIT](LICENSE) © 2026 Jhon Wheeler
