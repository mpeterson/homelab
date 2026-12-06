set quiet := true
set shell := ['bash', '-euo', 'pipefail', '-c']

cilium_dir := source_directory()

[private]
default:
    @just --list cilium

[doc('Render and verify both OnDelete holds from a local chart archive into a NEW private scratch directory')]
hold chart output:
    python3 "{{ cilium_dir }}/scripts/prepare.py" hold "{{ chart }}" "{{ output }}"

[doc('Render and verify isolated agent + Envoy preflight from a local chart archive into a NEW private scratch directory')]
preflight chart output:
    python3 "{{ cilium_dir }}/scripts/prepare.py" preflight "{{ chart }}" "{{ output }}"

[doc('Run offline guardrail regression tests (no chart download or cluster access)')]
test:
    PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s "{{ cilium_dir }}/tests" -p 'test_*.py'
