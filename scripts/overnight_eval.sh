#!/usr/bin/env bash
# Overnight proof run. Everything runs one after another, not in parallel:
# the free LLM tiers reject calls under parallel load (see
# docs/decisions/0009-decision-model-and-role-routes.md), and time taken is
# not what this run measures - results and cost are.
#
#   1. reset the main DB (migrate + seed)
#   2. our 72 eval cases            eval/run_eval.py
#   3. Bitext, 135 public cases      eval/public/run_bitext.py
#   4. tau2-bench retail, pass^1     eval/tau2/run_tau2.py --trials 1
#   5. tau2-bench retail, pass^3     same tag, --resume adds trials 2 and 3
#   6. "no verify" ablation on our cases (what the fact-check step buys)
#   The main DB is reseeded before steps 2, 3 and 6: eval cases that write
#   (cancel, item swap, exchange, address) use up seeded orders.
#
# Usage, from the repo root with `make up` running:
#   scripts/overnight_eval.sh            # everything
#   STEPS="ours bitext" scripts/overnight_eval.sh   # a subset
# Logs and a step summary go to eval/reports/overnight-<timestamp>/. Each
# harness writes its own JSON report to eval/reports/ as usual.
set -u
cd "$(dirname "$0")/.."

STAMP=$(date +%Y%m%dT%H%M)
OUT="eval/reports/overnight-$STAMP"
TAG="overnight-$STAMP"
STEPS=${STEPS:-"setup ours bitext tau2-load tau2-p1 tau2-p3 no-verify"}
mkdir -p "$OUT"

log() { echo "[$(date '+%F %T')] $*" | tee -a "$OUT/summary.txt"; }

run() {  # run <name> <command...> - from backend/, output to $OUT/<name>.log
    local name=$1; shift
    case " $STEPS " in *" $name "*) ;; *) log "skip  $name"; return 0 ;; esac
    log "start $name: $*"
    local start=$SECONDS
    (cd backend && "$@") > "$OUT/$name.log" 2>&1
    local code=$?
    log "end   $name exit=$code after $(( (SECONDS - start) / 60 )) min"
    return 0  # one failed step must not stop the night
}

log "steps: $STEPS"
# tau2-bench is installed under /tmp (see eval/tau2/run_tau2.py), which a
# reboot wipes. Say so up front instead of failing at 3 a.m.
if [[ " $STEPS " == *" tau2-"* && ! -x /tmp/tau2/venv/bin/python ]]; then
    log "WARNING: /tmp/tau2 missing - tau2 steps will fail; reinstall per eval/tau2/run_tau2.py header"
fi
if [[ " $STEPS " == *" setup "* ]]; then
    log "start setup: make migrate && make seed"
    if ! { make migrate && make seed; } > "$OUT/setup.log" 2>&1; then
        log "setup FAILED - see $OUT/setup.log"
        exit 1
    fi
    log "end   setup"
fi

# Eval cases that write (cancel, item swap, exchange, address change) use up
# seeded orders - an item swap is once per order. Reseed before every run on
# the main DB so each run starts from the same data. tau2 has its own DB.
reseed() { make seed >> "$OUT/reseed.log" 2>&1 || log "reseed FAILED"; }  # seed wipes the KB; make seed re-ingests it

[[ " $STEPS " == *" setup "* ]] || reseed
run ours       uv run python ../eval/run_eval.py --no-cache --retries 3
reseed
run bitext     uv run python ../eval/public/run_bitext.py --concurrency 2 --retries 3
run tau2-load  uv run python ../eval/tau2/run_tau2.py --load-only --reload
run tau2-p1    uv run python ../eval/tau2/run_tau2.py --trials 1 --concurrency 2 --tag "$TAG"
run tau2-p3    uv run python ../eval/tau2/run_tau2.py --trials 3 --concurrency 2 --resume --tag "$TAG"
reseed
run no-verify  uv run python ../eval/run_eval.py --no-cache --retries 3 --ablation no_verify

log "done. reports: eval/reports/ (eval-*.json, bitext-*.json, tau2-$TAG.*)"
