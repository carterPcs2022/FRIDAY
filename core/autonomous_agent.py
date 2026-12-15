"""core/autonomous_agent.py — FRIDAY acts without being asked. Monitors
run on their own schedules and alert (voice + push) when something
actually needs attention, deduped so the same thing doesn't repeat
within an hour."""
import os
import time
import threading
from datetime import datetime, timedelta, timezone
from core.clock import now_local
from pathlib import Path

TASK_FILE = Path("memory/friday_tasks.json")


class AutonomousAgent:

    def __init__(self):
        self._running = False
        self._actions_taken = []
        # 10 independent monitor threads all call _alert() on their own
        # schedules and can genuinely overlap in real time — without this,
        # two concurrent alerts racing on the read-slice-reassign below
        # could silently drop one's dedup entry.
        self._actions_lock = threading.Lock()
        self._mac_bridge_failures = 0

    def start(self):
        """Start all autonomous monitors."""
        self._running = True

        monitors = [
            ("battery_watch", self._battery_monitor, 300),
            ("task_staleness", self._task_staleness, 3600),
            ("relationship", self._relationship_check, 86400),
            ("meal_reminder", self._meal_reminder, 3600),
            ("sunday_brief", self._sunday_brief, 3600),
            ("weather_alert", self._weather_alert, 3600),
            ("news_spike", self._news_spike, 7200),
            ("hydration", self._hydration_check, 1800),
            ("movement", self._movement_reminder, 5400),
            ("bill_check", self._bill_check, 3600),
            ("email_check", self._email_check, 3600),
            ("meeting_prep", self._meeting_prep, 300),
            ("emotional_check", self._morning_emotional_check, 3600),
            ("goal_nudge", self._goal_nudge, 86400),
            ("calibration_check", self._calibration_check, 86400),
            ("mac_bridge_check", self._mac_bridge_check, 1800),
            # Was every 12h -- on Render's free 512MB plan, voice mp3s
            # (services/friday_voice.py, one per spoken reply) plus
            # everything else in the container's writable layer count
            # against that same memory cgroup, so 12h of unswept files
            # under real usage is enough to OOM-kill the single worker
            # before this ever runs. Confirmed live: a ~30-request test
            # burst pushed memory from 456MB to 527MB in under 2 minutes
            # (Render's own metrics) and the process was killed and
            # restarted mid-request. Runs every 10 minutes now instead --
            # see services/disk_cleanup.py's matching TTL cut.
            ("disk_cleanup", self._disk_cleanup, 600),
            ("medicine_check", self._medicine_check, 300),
            ("memory_backup", self._memory_backup, 86400),
            ("system_health_check", self._system_health_check, 3600),
            ("memory_alarm", self._memory_alarm, 120),
            ("brain_health_alarm", self._brain_health_alarm, 600),
        ]

        for name, fn, interval in monitors:
            t = threading.Thread(
                target=self._run_monitor,
                args=(name, fn, interval),
                daemon=True
            )
            t.start()
            time.sleep(2)  # Stagger starts

        print("[FRIDAY Autonomous] All monitors started")

    def _run_monitor(self, name: str, fn, interval: int):
        """Run a monitor on its schedule."""
        time.sleep(30)  # Initial delay
        while self._running:
            try:
                fn()
            except Exception as e:
                print(f"[Autonomous:{name}] {e}")
            time.sleep(interval)

    # ── Battery monitor ──────────────────────────────────────────────────────
    def _battery_monitor(self):
        """FRIDAY notices your battery before you do. Alerts at 20% and 10%."""
        mac_url = os.getenv("MAC_BRIDGE_URL", "")
        if not mac_url:
            return
        try:
            import httpx
            # bridge.py's before_request auth reads the token from the
            # request body OR the Authorization header for every /mac/*
            # route uniformly — this was a bare GET with neither, so it
            # 401'd correctly (bridge.py wasn't inconsistent; this call
            # just never sent credentials at all).
            r = httpx.get(
                f"{mac_url}/mac/battery", timeout=3,
                headers={"Authorization": f"Bearer {os.getenv('MAC_BRIDGE_TOKEN', '')}"},
            )
            data = r.json()
            pct = int(data.get("battery", 100))

            if pct <= 10:
                self._alert("Boss, Mac battery at 10%. Plug in now.", priority="high")
            elif pct <= 20:
                self._alert(f"Mac battery at {pct}%, boss.", priority="normal")
        except Exception:
            pass

    # ── Task staleness ───────────────────────────────────────────────────────
    def _task_staleness(self):
        """FRIDAY flags tasks that have been sitting for 7+ days without progress."""
        try:
            import json
            if not TASK_FILE.exists():
                return
            tasks = json.loads(TASK_FILE.read_text())

            now = datetime.now()
            old_tasks = []
            for task in tasks:
                if task.get("done"):
                    continue
                added = task.get("added", "")
                if not added:
                    continue
                try:
                    age = (now - datetime.fromisoformat(added)).days
                    if age >= 7:
                        old_tasks.append(task)
                except Exception:
                    pass

            if old_tasks:
                names = ", ".join(t["task"][:30] for t in old_tasks[:3])
                self._alert(
                    f"Boss, {len(old_tasks)} tasks have been sitting for a week: {names}",
                    priority="normal"
                )
        except Exception:
            pass

    # ── Relationship check ───────────────────────────────────────────────────
    def _relationship_check(self):
        """FRIDAY notices when you haven't talked to important people in
        too long. Only runs once per day (interval=86400)."""
        try:
            from services.friday_relationships import relationships
            overdue = relationships.who_needs_attention()
            if not overdue:
                return

            worst = overdue[0]
            if worst["days_since"] >= 30:
                self._alert(
                    f"Boss, you haven't talked to {worst['name']} in {worst['days_since']} days.",
                    priority="normal"
                )
        except Exception:
            pass

    # ── Meal reminder ────────────────────────────────────────────────────────
    def _meal_reminder(self):
        """FRIDAY notices when it's mealtime and you haven't mentioned eating."""
        hour = now_local().hour
        MEAL_HOURS = {8: "breakfast", 13: "lunch", 19: "dinner"}

        if hour not in MEAL_HOURS:
            return

        meal = MEAL_HOURS[hour]
        key = f"meal_{meal}_{datetime.now().date()}"
        flag = Path(f"logs/.{key}")
        if flag.exists():
            return
        flag.parent.mkdir(parents=True, exist_ok=True)
        flag.touch()

        self._alert(f"It's {meal} time, boss. Have you eaten?", priority="low")

    # ── Medicine check ───────────────────────────────────────────────────────
    def _medicine_check(self):
        """Check for due and missed medicines."""
        try:
            from services.friday_medicine import medicine_tracker
            if not medicine_tracker:
                return

            due = medicine_tracker.get_due_now(window_minutes=5)
            for med in due:
                key = f"med_due_{med['name']}_{med['scheduled_time']}_{datetime.now().date()}"
                flag = Path(f"logs/.{key}")
                if flag.exists():
                    continue
                flag.parent.mkdir(exist_ok=True)
                flag.touch()

                dosage_str = f" — {med['dosage']}" if med.get('dosage') else ""
                self._alert(
                    f"Time to take {med['name']}{dosage_str}, boss.",
                    priority="high",
                    title="FRIDAY — Medicine Reminder"
                )

            missed = medicine_tracker.get_missed_today()
            for med in missed:
                key = f"med_missed_{med['name']}_{datetime.now().date()}"
                flag = Path(f"logs/.{key}")
                if flag.exists():
                    continue
                flag.parent.mkdir(exist_ok=True)
                flag.touch()

                self._alert(
                    f"Boss, you may have missed {med['name']} — "
                    f"it was due {med['minutes_late']} minutes ago "
                    f"at {med['scheduled_time']}.",
                    priority="high",
                    title="FRIDAY — Missed Dose"
                )
        except Exception as e:
            print(f"[FRIDAY] Medicine check error: {e}")

    # ── Sunday weekly brief ──────────────────────────────────────────────────
    def _sunday_brief(self):
        """Every Sunday night FRIDAY auto-generates a full weekly review
        (tasks completed/pending, journal entries, habit streaks) and
        sends it."""
        now = now_local()
        if now.weekday() != 6:  # Not Sunday
            return
        if now.hour != 20:  # 8pm
            return

        key = f"sunday_brief_{now.date()}"
        flag = Path(f"logs/.{key}")
        if flag.exists():
            return
        flag.parent.mkdir(parents=True, exist_ok=True)
        flag.touch()

        import json

        def _get_tasks() -> list:
            if not TASK_FILE.exists():
                return []
            try:
                return json.loads(TASK_FILE.read_text())
            except Exception:
                return []

        tasks = _get_tasks()
        week_tasks = []
        for t in tasks:
            if not t.get("done"):
                continue
            try:
                if (now - datetime.fromisoformat(t.get("completed", "1970-01-01"))).days < 7:
                    week_tasks.append(t)
            except Exception:
                pass
        pending_tasks = [t for t in tasks if not t.get("done")]

        journal_count = 0
        try:
            from services.friday_journal import journal
            journal_count = len(journal.recent_entries(7))
        except Exception:
            pass

        streaks = {}
        try:
            from services.friday_habits import habits
            streaks = habits.all_streaks()
        except Exception:
            pass

        from core.friday_brain import friday_brain
        result = friday_brain.think(
            f"Weekly review — Sunday {now.strftime('%B %d')}:\n"
            f"Tasks completed this week: {len(week_tasks)}\n"
            f"Tasks still pending: {len(pending_tasks)}\n"
            f"Journal entries: {journal_count}\n"
            f"Active habit streaks: {streaks}\n\n"
            f"Generate a warm, honest weekly review. What went well? "
            f"What's pending? One thing to focus on next week?\n"
            f"Under 100 words. FRIDAY Sunday tone."
        )
        brief = result.get("response", "")
        if brief:
            self._alert(brief, priority="normal", title="FRIDAY — Weekly Review")

    # ── Weather alert ────────────────────────────────────────────────────────
    def _weather_alert(self):
        """FRIDAY checks weather and alerts about significant changes."""
        try:
            import httpx
            r = httpx.get("https://wttr.in/?format=j1", timeout=5)
            data = r.json()
            current = data.get("current_condition", [{}])[0]
            feels = current.get("FeelsLikeF", "")
            desc = current.get("weatherDesc", [{}])[0].get("value", "")
            precip = float(current.get("precipMM", "0"))

            if precip > 5:
                self._alert(
                    f"Rain coming, boss. Currently {desc}, feels like {feels}°F.",
                    priority="low"
                )
        except Exception:
            pass

    # ── News spike detection ─────────────────────────────────────────────────
    def _news_spike(self):
        """FRIDAY alerts when something big happens in areas you care about.
        Only fires if truly significant."""
        try:
            from core.friday_brain import friday_brain
            from core.tools.web import search

            results = search("breaking major news AI technology", 3)
            if not results:
                return

            result = friday_brain.think(
                f"News check:\n"
                + "\n".join(f"- {r.get('title', '')}" for r in results[:3])
                + "\n\nIs any of this significant enough to interrupt the user? "
                  "Reply YES or NO and why in under 10 words."
            )
            response = result.get("response", "NO")
            if response.upper().startswith("YES"):
                title = results[0].get("title", "")
                self._alert(f"Boss, significant news: {title[:80]}", priority="normal")
        except Exception:
            pass

    # ── Quiet hours ───────────────────────────────────────────────────────────
    def _is_quiet_hours(self) -> bool:
        """Routine wellness nudges (hydration, movement) shouldn't wake the
        boss up or buzz his phone overnight — only these two opt in to this
        check, not every monitor, since health/security escalations (Mayday,
        critical health, lockdown alerts) are deliberately never silenced."""
        hour = now_local().hour
        return hour >= 23 or hour < 7

    # ── Hydration reminder ───────────────────────────────────────────────────
    def _hydration_check(self):
        """Every ~2 hours between 8am-10pm, nudge about water."""
        if self._is_quiet_hours():
            return
        hour = now_local().hour
        if 8 <= hour <= 22:
            key = f"hydration_{now_local().date()}_{hour // 2}"
            flag = Path(f"logs/.{key}")
            if not flag.exists():
                flag.parent.mkdir(parents=True, exist_ok=True)
                flag.touch()
                self._alert("Don't forget to drink water, boss.", priority="low")

    # ── Movement reminder ────────────────────────────────────────────────────
    def _movement_reminder(self):
        """Remind to move roughly every 90 minutes (interval=5400)."""
        if self._is_quiet_hours():
            return
        key = f"move_{now_local().date()}_{now_local().hour}"
        flag = Path(f"logs/.{key}")
        if flag.exists():
            return
        flag.parent.mkdir(parents=True, exist_ok=True)
        flag.touch()
        self._alert("You've been sitting a while, boss. Take a quick break.", priority="low")

    # ── Bill/subscription reminder ───────────────────────────────────────────
    def _bill_check(self):
        """Alerts within a few days of a bill's monthly due_day. _alert()'s
        own hour-based dedup keeps this from repeating more than once an
        hour even though this window can span several days."""
        try:
            from core.friday_bills import get_bills
            bills = get_bills()
            today = datetime.now().day
            for bill in bills:
                if abs(bill.get("due_day", 0) - today) <= 2:
                    self._alert(
                        f"Boss, {bill['name']} is due soon. ${bill.get('amount', 0):.0f}",
                        priority="normal"
                    )
        except Exception:
            pass

    # ── Urgent email check ───────────────────────────────────────────────────
    def _email_check(self):
        try:
            from services.friday_gmail import friday_gmail
            if not friday_gmail:
                return
            urgent = friday_gmail.get_urgent()
            if urgent:
                subjects = ", ".join(e["subject"][:30] for e in urgent[:2])
                self._alert(f"Boss, urgent email: {subjects}", priority="normal")
        except Exception:
            pass

    # ── Meeting prep ─────────────────────────────────────────────────────────
    def _meeting_prep(self):
        """Real calendar-based prep when Google Calendar is connected —
        briefs on anything starting within 30 minutes, deduped per event
        (not just per message) so a 5-minute poll interval doesn't refire
        for the same meeting repeatedly during its prep window. Falls
        back to guessing off the task list when there's no calendar."""
        try:
            from services.friday_calendar import friday_calendar
            if friday_calendar and friday_calendar.is_connected():
                self._meeting_prep_from_calendar(friday_calendar)
                return
        except Exception:
            pass
        self._meeting_prep_from_tasks()

    def _meeting_prep_from_calendar(self, friday_calendar):
        upcoming = friday_calendar.get_upcoming(hours=1)
        now = datetime.now(timezone.utc)
        for event in upcoming:
            start_raw = event.get("start", "")
            if not start_raw:
                continue
            try:
                start = datetime.fromisoformat(start_raw.replace("Z", "+00:00"))
            except Exception:
                continue
            minutes_until = (start - now).total_seconds() / 60
            if not (0 <= minutes_until <= 30):
                continue

            key = f"meeting_prep_{event.get('id', event.get('title', ''))}"
            flag = Path(f"logs/.{key}")
            if flag.exists():
                continue
            flag.parent.mkdir(parents=True, exist_ok=True)
            flag.touch()

            from core.friday_brain import friday_brain
            result = friday_brain.think(
                f"Pre-meeting brief for: {event.get('title', 'meeting')}\n"
                f"Starting in {int(minutes_until)} minutes.\n\n"
                f"What should boss know going in? Under 20 words. FRIDAY briefing style."
            )
            if result.get("response"):
                self._alert(result["response"], title="FRIDAY — Meeting Prep", priority="normal")

            # Recognizance auto-trigger — only for meetings with attendees
            # (a solo blocked-off hold has no one to recon). Reuses the same
            # per-event flag file above rather than a second dedup key, so
            # the 5-minute poll can't refire this any more than the prep
            # brief itself can.
            attendees = event.get("attendees") or []
            if attendees:
                try:
                    from services.recognizance import recognizance
                    names = ", ".join(a.get("email", "") for a in attendees[:5] if a.get("email"))
                    recon = recognizance.scout(
                        f"Upcoming meeting '{event.get('title', 'meeting')}' with {names or 'attendees'}"
                    )
                    if recon.get("brief"):
                        self._alert(recon["brief"], title="FRIDAY — Recon", priority="normal")
                except Exception:
                    pass

    def _meeting_prep_from_tasks(self):
        """No calendar connected — best-effort guess off the task list.
        _alert()'s hour-based dedup keeps this from repeating more than
        once an hour."""
        try:
            import json
            if not TASK_FILE.exists():
                return
            tasks = json.loads(TASK_FILE.read_text())
            meeting_tasks = [
                t for t in tasks
                if any(w in t.get("task", "").lower()
                      for w in ["meeting", "call", "interview", "standup", "review", "sync"])
                and not t.get("done")
            ]
            if not meeting_tasks:
                return

            task = meeting_tasks[0]
            from core.friday_brain import friday_brain
            result = friday_brain.think(
                f"Pre-meeting brief for: {task['task']}\n\n"
                f"What should boss know going in? Under 20 words. FRIDAY briefing style."
            )
            if result.get("response"):
                self._alert(result["response"], title="FRIDAY — Meeting Prep", priority="normal")
        except Exception:
            pass

    # ── Morning emotional check-in ───────────────────────────────────────────
    def _morning_emotional_check(self):
        """Only at 8am, once per day."""
        if now_local().hour != 8:
            return
        key = f"emotional_check_{datetime.now().date()}"
        flag = Path(f"logs/.{key}")
        if flag.exists():
            return
        flag.parent.mkdir(parents=True, exist_ok=True)
        flag.touch()

        try:
            from services.friday_continuity import continuity
            from server import _log
            followup = continuity.morning_emotional_check()
            if followup:
                _log("FRIDAY", followup, "emotional_followup")
        except Exception:
            pass

    # ── Weekly goal nudge ─────────────────────────────────────────────────────
    def _goal_nudge(self):
        """Only on Wednesdays, once per day."""
        if datetime.now().weekday() != 2:
            return
        key = f"goal_nudge_{datetime.now().date()}"
        flag = Path(f"logs/.{key}")
        if flag.exists():
            return
        flag.parent.mkdir(parents=True, exist_ok=True)
        flag.touch()

        try:
            from services.friday_goals import goals
            nudge = goals.nudge_neglected()
            if nudge:
                self._alert(nudge, title="FRIDAY — Goals")
        except Exception:
            pass

    # ── Weekly calibration nudge ─────────────────────────────────────────────
    def _calibration_check(self):
        """Only on Mondays, once per day — surfaces the single oldest
        unresolved probability call (see PROBABILITY_TRIGGERS in
        server.py) so it actually gets checked against reality instead of
        accumulating unresolved forever."""
        if datetime.now().weekday() != 0:  # Not Monday
            return
        key = f"calibration_check_{datetime.now().date()}"
        flag = Path(f"logs/.{key}")
        if flag.exists():
            return
        flag.parent.mkdir(parents=True, exist_ok=True)
        flag.touch()

        try:
            from services.friday_calibration import calibration
            unresolved = calibration.get_unresolved(days_old=7)
            if not unresolved:
                return
            oldest = unresolved[0]
            self._alert(
                f"Boss, you called {oldest['probability']}% on \"{oldest['question'][:60]}\" "
                f"a week ago — how'd that turn out?",
                title="FRIDAY — Calibration", priority="low"
            )
        except Exception:
            pass

    # ── Mac Bridge health ─────────────────────────────────────────────────────
    def _mac_bridge_check(self):
        """Same /mac/battery ping _battery_monitor already uses (the only
        Mac Bridge route this repo is known to poll) — a real GET/response
        cycle rather than just checking whether the URL is configured.
        Debounced to 2 consecutive failures before alerting so a single
        dropped request on an otherwise-fine bridge doesn't page anyone.

        Also remembers the last known battery reading while the bridge was
        up: production logs showed hours of repeated "unreachable" alerts
        correlating with the Mac's battery having been in the 13-20% range
        — almost certainly the Mac going to sleep on low power (killing
        bridge.py/the tunnel) rather than a real crash needing intervention
        each time. When that's the likely cause, note it in the alert and
        throttle re-alerts to every 2 hours instead of ~hourly, since it's
        overwhelmingly likely to be the same already-known cause repeating."""
        mac_url = os.getenv("MAC_BRIDGE_URL", "")
        if not mac_url:
            return
        try:
            import httpx
            r = httpx.get(
                f"{mac_url}/mac/battery", timeout=5,
                headers={"Authorization": f"Bearer {os.getenv('MAC_BRIDGE_TOKEN', '')}"},
            )
            ok = r.status_code == 200
            if ok:
                try:
                    self._last_known_battery = r.json().get("battery")
                except Exception:
                    pass
        except Exception:
            ok = False

        if ok:
            self._mac_bridge_failures = 0
            return

        self._mac_bridge_failures += 1
        if self._mac_bridge_failures < 2:
            return

        last_batt = getattr(self, "_last_known_battery", None)
        likely_sleep = last_batt is not None and last_batt < 20
        cooldown = 7200 if likely_sleep else 0  # 2hrs when a known cause likely applies; otherwise the 2-failure debounce above is throttle enough
        last_alert_ts = getattr(self, "_last_mac_bridge_alert_ts", 0)
        self._mac_bridge_failures = 0  # avoid re-checking the threshold every 30 min regardless of whether we actually alert below

        if time.time() - last_alert_ts < cooldown:
            return  # same known likely cause as the last alert — don't re-page yet

        battery_context = (
            f" Last known battery was {last_batt}% — likely went to sleep from low power rather than crashed."
            if likely_sleep else ""
        )
        self._alert(f"Mac Bridge isn't responding, boss.{battery_context}", priority="high")
        self._last_mac_bridge_alert_ts = time.time()

    # ── Disk cleanup ──────────────────────────────────────────────────────────
    def _disk_cleanup(self):
        """Old voice mp3s/logs/dedup flag files pile up on Render's disk
        with nothing else ever clearing them — see services/disk_cleanup.py.
        Only worth a log line if it actually freed something meaningful."""
        try:
            from services import disk_cleanup
            result = disk_cleanup.clean()
            if result.get("freed_bytes", 0) > 1_000_000:
                print(f"[FRIDAY Autonomous] disk_cleanup freed {result['freed_bytes'] / 1024 / 1024:.1f}MB "
                      f"({len(result.get('removed', []))} files)")
        except Exception:
            pass

    # ── Memory backup ────────────────────────────────────────────────────────
    def _memory_backup(self):
        """FRIDAY had no backup of her own memory files at all before this —
        see services/backup.py. Only worth a log line, not an alert; a
        failed backup isn't urgent enough to page over, and the next run
        24h later will just try again."""
        try:
            from services import backup
            result = backup.backup_all()
            print(f"[FRIDAY Autonomous] memory_backup: {len(result.get('backed_up', []))} files -> "
                  f"memory/backups/ ({result.get('ts', '')})")
        except Exception as e:
            print(f"[Autonomous:memory_backup] {e}")

    # ── System health check ──────────────────────────────────────────────────
    def _system_health_check(self):
        """Hourly sweep over services/system_doctor.full_check() (APIs, Mac
        Bridge, disk, memory files, config) — alerts only when something's
        actually unhealthy, same pattern as every other monitor here."""
        try:
            from services import system_doctor
            result = system_doctor.full_check()
            if not result.get("healthy", True):
                failing = [name for name, check in result.get("checks", {}).items()
                          if check.get("ok") is False]
                self._alert(f"System health check found an issue: {', '.join(failing)}, boss.", priority="high")
        except Exception as e:
            print(f"[Autonomous:system_health_check] {e}")

    # ── Memory alarm ─────────────────────────────────────────────────────────
    @staticmethod
    def _memory_used_mb() -> float:
        """Container memory in MB. Render's OOM killer counts the whole
        container (cgroup), not just this process, so read the cgroup first
        and fall back to this process's RSS."""
        for path in ("/sys/fs/cgroup/memory.current",
                     "/sys/fs/cgroup/memory/memory.usage_in_bytes"):
            try:
                return int(Path(path).read_text().strip()) / 1024 / 1024
            except Exception:
                continue
        try:
            import psutil
            return psutil.Process().memory_info().rss / 1024 / 1024
        except Exception:
            return 0.0

    def _memory_alarm(self):
        """Warn BEFORE the 512MB OOM kill instead of dying silently. Tries a
        garbage collect + disk cleanup first; alerts at most once an hour."""
        try:
            limit_mb = float(os.getenv("FRIDAY_MEM_ALARM_MB", "470"))
            used = self._memory_used_mb()
            if used < limit_mb:
                return
            try:
                import gc
                gc.collect()
                from services import disk_cleanup
                disk_cleanup.clean()
            except Exception:
                pass
            used = self._memory_used_mb()
            if used < limit_mb:
                return
            now = time.time()
            if now - getattr(self, "_last_mem_alarm", 0) < 3600:
                return
            self._last_mem_alarm = now
            self._alert(f"Memory's at {used:.0f}MB, boss — close to the 512MB limit. "
                        f"I might restart soon.", priority="high")
        except Exception as e:
            print(f"[Autonomous:memory_alarm] {e}")

    def _brain_health_alarm(self):
        """If Claude calls keep failing (retired model ID, bad key, outage)
        FRIDAY quietly falls back to a weaker provider and the boss never
        finds out. After 3 failures in a row, say so -- once per 6 hours."""
        try:
            from core import friday_brain as fb
            if not fb.ANTHROPIC_KEY:
                return
            if fb._anthropic_fail_streak < 3 or time.time() - fb._last_anthropic_failure > 1800:
                return
            now = time.time()
            if now - getattr(self, "_last_brain_alarm", 0) < 6 * 3600:
                return
            self._last_brain_alarm = now
            self._alert(f"My Claude brain's failing ({fb._anthropic_fail_streak} calls in a row, "
                        f"{fb._last_anthropic_error or 'unknown error'}), boss. Could be a retired "
                        f"model ID, a bad API key, or an outage. Check the Render logs.",
                        priority="high")
        except Exception as e:
            print(f"[Autonomous:brain_health_alarm] {e}")

    # ── Alert dispatcher ─────────────────────────────────────────────────────
    def _alert(self, message: str, priority: str = "normal", title: str = "FRIDAY"):
        """Send alert through all channels."""
        # Hold non-urgent alerts during an active focus session — server.py
        # owns _FOCUS_SESSION; imported at call time (not at module load)
        # since server.py starts this agent's thread from inside its own
        # startup code, so importing it back at module scope would be
        # circular.
        try:
            from server import _FOCUS_SESSION
            if _FOCUS_SESSION.get("active") and priority != "high":
                return
        except Exception:
            pass

        # Dedupe — don't repeat same alert within the hour. Check-then-
        # record has to be one atomic step: two monitor threads racing
        # through this with only the append protected (not the check)
        # could both pass the dedup test for the same message and both
        # alert.
        msg_key = message[:50]
        with self._actions_lock:
            recent = [
                a for a in self._actions_taken
                if a.get("msg", "")[:50] == msg_key and time.time() - a.get("ts", 0) < 3600
            ]
            if recent:
                return
            self._actions_taken.append({"msg": message, "ts": time.time()})
            self._actions_taken = self._actions_taken[-100:]

        print(f"[FRIDAY Autonomous] {title}: {message}")

        try:
            from services.friday_voice import speak
            speak(message)
        except Exception:
            pass

        # Routed through services/notifications.py rather than a raw
        # Pushover call: "high" (battery critical, Mac Bridge down, health
        # check failing) still pushes to the phone; "normal" (weekly
        # review, urgent email, meeting prep, news, goal nudges) and "low"
        # (hydration/break/meal reminders) now go to the HUD only, not a
        # push notification for every routine nudge.
        try:
            from services.notifications import notify, Priority
            level = {"high": Priority.HIGH, "normal": Priority.WARNING, "low": Priority.INFO}.get(priority, Priority.WARNING)
            notify(title, message, level)
        except Exception as e:
            print(f"[FRIDAY Autonomous] notify failed: {e}")


autonomous = AutonomousAgent()
