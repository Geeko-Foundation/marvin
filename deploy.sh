#!/usr/bin/env bash
# Deploy Marvin: pull master, update dependencies, migrate, collect static files,
# install any changed systemd units, restart the services and check the site answers.
#
# Run it on the server as the user that owns the project folder (isupport), from anywhere:
#     ./deploy.sh              # deploys master
#     ./deploy.sh some-branch  # deploys another branch, for a trial
#
# It needs sudo for systemctl unless it is run as root. It never deletes anything and it
# refuses to run over uncommitted changes. It does not roll back by itself, because a
# migration may not be reversible; the last line tells you how to go back by hand.
#
# This file is part of what it pulls, so it is written to survive being replaced:
#   * everything is inside main(), which bash reads in full before running any of it, so a
#     file changed underneath it cannot be half-read;
#   * after pulling, it starts itself again, so the steps that follow always come from the
#     version just pulled, not from the copy that was running when the deploy began.
#
# Settings you can override from the environment:
#     BRANCH        branch to deploy                       (default: master)
#     REMOTE        git remote to pull from                (default: origin)
#     HEALTH_URL    page that must answer 200 afterwards   (default: http://127.0.0.1:5002/login/)
#     HEALTH_HOST   public host name to send with it       (default: from SITE_BASE_URL)
#     WEB_UNIT      the web service                        (default: marvin-web.service)
#     TIMER_UNIT    the housekeeping timer                 (default: marvin-housekeeping.timer)

set -euo pipefail

main() {
    local APP_DIR BRANCH REMOTE HEALTH_URL WEB_UNIT TIMER_UNIT UNIT_DIR VENV_PYTHON SUDO
    local PREVIOUS CURRENT ROLLBACK CHANGED OK unit
    APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
    BRANCH="${1:-${BRANCH:-master}}"
    REMOTE="${REMOTE:-origin}"
    HEALTH_URL="${HEALTH_URL:-http://127.0.0.1:5002/login/}"
    WEB_UNIT="${WEB_UNIT:-marvin-web.service}"
    TIMER_UNIT="${TIMER_UNIT:-marvin-housekeeping.timer}"
    UNIT_DIR="/etc/systemd/system"
    VENV_PYTHON="$APP_DIR/.venv/bin/python"

    # The same settings the service runs with, so migrate and collectstatic act on production.
    export DJANGO_SETTINGS_MODULE="${DJANGO_SETTINGS_MODULE:-marvin.prod_settings}"

    say() { printf '\n==> %s\n' "$*"; }
    die() { printf '\nERROR: %s\n' "$*" >&2; exit 1; }

    if [ "$(id -u)" -eq 0 ]; then SUDO=""; else SUDO="sudo"; fi

    cd "$APP_DIR"
    [ -x "$VENV_PYTHON" ] || die "no virtualenv at $APP_DIR/.venv (create it first: uv sync, or python -m venv .venv)"

    if [ -z "${MARVIN_DEPLOY_PULLED:-}" ]; then
        # ---- phase 1: get the code -----------------------------------------------------
        # One deploy at a time. The lock is held by this open file, which the second phase
        # inherits, so it lasts until the whole deploy ends.
        exec 9>"/tmp/marvin-deploy.lock"
        flock -n 9 || die "another deploy is already running"

        say "Checking the working copy"
        if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
            git status --short --untracked-files=no
            die "there are uncommitted changes here; commit, stash or discard them first"
        fi

        PREVIOUS="$(git rev-parse HEAD)"
        say "Pulling $REMOTE/$BRANCH (currently at ${PREVIOUS:0:9})"
        git fetch --prune "$REMOTE" "$BRANCH"
        # Before switching: checking out a branch without deploy.sh would remove this file.
        git cat-file -e "$REMOTE/$BRANCH:deploy.sh" 2>/dev/null \
            || die "deploy.sh is not in $REMOTE/$BRANCH, so there is nothing to carry on with (nothing was changed)"
        git checkout "$BRANCH"
        git merge --ff-only "$REMOTE/$BRANCH" || die "$BRANCH cannot be fast-forwarded to $REMOTE/$BRANCH (local commits?)"
        if ! git diff --quiet "$PREVIOUS" HEAD -- deploy.sh; then
            echo "deploy.sh itself changed in this update; continuing with the new version."
        fi
        # Carry on in the file that was just pulled (run by bash, so it needs no execute bit).
        export MARVIN_DEPLOY_PULLED=1 MARVIN_DEPLOY_PREVIOUS="$PREVIOUS"
        exec bash "$APP_DIR/deploy.sh" "$BRANCH"
    fi

    # ---- phase 2: everything after the pull, from the version that was pulled ------------
    PREVIOUS="$MARVIN_DEPLOY_PREVIOUS"
    CURRENT="$(git rev-parse HEAD)"
    # Not this script again: it would check out the branch straight back. A migration that went
    # in with the new code may need undoing by hand first (manage.py migrate <app> <number>).
    ROLLBACK="git checkout ${PREVIOUS:0:9} && uv sync --frozen && sudo systemctl restart $WEB_UNIT"

    if [ "$PREVIOUS" = "$CURRENT" ]; then
        echo "Already up to date at ${CURRENT:0:9}; carrying on so settings and units are still applied."
    else
        echo "Updated ${PREVIOUS:0:9} -> ${CURRENT:0:9}:"
        git --no-pager log --oneline "$PREVIOUS..$CURRENT" | head -20
    fi

    # --- dependencies ----------------------------------------------------------------
    say "Installing dependencies"
    if command -v uv >/dev/null 2>&1; then
        uv sync --frozen
    else
        "$VENV_PYTHON" -m pip install --quiet -r requirements.txt
    fi

    # --- check before touching anything running ----------------------------------------
    say "Checking the configuration"
    "$VENV_PYTHON" manage.py check --deploy

    say "Applying database migrations"
    "$VENV_PYTHON" manage.py migrate --noinput
    # Holds the sign-in limits; running it again is harmless.
    "$VENV_PYTHON" manage.py createcachetable

    say "Collecting static files"
    "$VENV_PYTHON" manage.py collectstatic --noinput

    # --- systemd units -------------------------------------------------------------------
    say "Installing changed systemd units"
    CHANGED=0
    for unit in marvin-web.service marvin-housekeeping.service marvin-housekeeping.timer; do
        if [ -f "$APP_DIR/$unit" ] && ! cmp -s "$APP_DIR/$unit" "$UNIT_DIR/$unit"; then
            echo "  updating $unit"
            $SUDO install -m 0644 "$APP_DIR/$unit" "$UNIT_DIR/$unit"
            CHANGED=1
        fi
    done
    if [ "$CHANGED" -eq 1 ]; then $SUDO systemctl daemon-reload; else echo "  none changed"; fi

    # --- restart ---------------------------------------------------------------------------
    say "Restarting $WEB_UNIT"
    # People with the chat open are told to reconnect, and their pages do so by themselves.
    $SUDO systemctl restart "$WEB_UNIT"
    # Enabling is harmless when it already is, and it covers the first deploy.
    $SUDO systemctl enable --now "$TIMER_UNIT"

    # --- did it come back? -------------------------------------------------------------------
    say "Waiting for $HEALTH_URL"
    # Production only answers its public host name and redirects plain HTTP to HTTPS, so ask the
    # way Apache does: with that Host and X-Forwarded-Proto. Without them the answer is a 400
    # or a 301 even when the site is perfectly well.
    if [ -z "${HEALTH_HOST:-}" ]; then
        HEALTH_HOST="$("$VENV_PYTHON" -c 'import django; django.setup(); from urllib.parse import urlsplit; from django.conf import settings; print(urlsplit(settings.SITE_BASE_URL).netloc)' 2>/dev/null || true)"
    fi
    local HEALTH_ARGS=(-H "X-Forwarded-Proto: https")
    [ -n "$HEALTH_HOST" ] && HEALTH_ARGS+=(-H "Host: $HEALTH_HOST")
    OK=0
    for _ in $(seq 1 30); do
        if [ "$(curl -s -o /dev/null -w '%{http_code}' --max-time 3 "${HEALTH_ARGS[@]}" "$HEALTH_URL" || true)" = "200" ]; then OK=1; break; fi
        sleep 1
    done

    if [ "$OK" -ne 1 ]; then
        $SUDO systemctl --no-pager --lines=15 status "$WEB_UNIT" || true
        echo
        echo "The site did not answer 200. Logs:   journalctl -u ${WEB_UNIT%.service} -n 50"
        echo "To go back to the previous code:   $ROLLBACK"
        exit 1
    fi

    $SUDO systemctl is-active "$WEB_UNIT" "$TIMER_UNIT"
    say "Deployed ${CURRENT:0:9} on $BRANCH"
    echo "To go back:  $ROLLBACK"
}

# Bash has now read the whole of main() above. Run it, and stop here, so nothing that is
# appended to or rewritten in this file while it runs is ever read as a command.
main "$@"
exit $?
