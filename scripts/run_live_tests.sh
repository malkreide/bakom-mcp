#!/usr/bin/env bash
# Zwei getrennte Berichte. Nur der letzte Durchgang bestimmt das Urteil.
set -eu
for attempt in 1 2; do
  export LIVE_REPORT_DIR="live-results/attempt-$attempt"
  mkdir -p live-results
  mkdir "$LIVE_REPORT_DIR"
  # Auch bei einem Absturz darf kein Bericht des ersten Durchgangs einspringen.
  pytest tests/ -m live -v --tb=short \
    --junitxml="$LIVE_REPORT_DIR/live-report.xml" 2>&1 | tee "$LIVE_REPORT_DIR/live-output.txt"
  status=${PIPESTATUS[0]}
  echo "$status" > "$LIVE_REPORT_DIR/pytest-exit.txt"
  {
    echo "### Live-Tests · Durchgang $attempt (pytest-Exit $status)"
    echo
    if [[ -s "$LIVE_REPORT_DIR/sources.md" ]]; then
      cat "$LIVE_REPORT_DIR/sources.md"
    else
      echo "Keine Messdaten verfügbar."
    fi
    echo
  } >> "$GITHUB_STEP_SUMMARY"
  if [[ $status == 0 || $attempt == 2 ]]; then
    echo "attempt=$attempt" >> "$GITHUB_OUTPUT"
    echo "pytest_exit=$status" >> "$GITHUB_OUTPUT"
    break
  fi
  echo "::warning::Erster Lauf fehlgeschlagen (exit $status) — Wiederholung in 60s."
  sleep 60
done
