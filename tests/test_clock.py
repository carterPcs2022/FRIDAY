"""tests/test_clock.py -- time-of-day decisions use the boss's clock.

The server runs on UTC. Before core/clock.py, quiet hours (11pm-7am) were
evaluated against server time, so on a UTC host they covered 7pm-3am for
an Eastern-time boss: nudges buzzing at 4am, silence at 8pm. The morning
brief and "what time is it" had the same problem.
"""
from datetime import datetime
from unittest import mock

import core.autonomous_agent as agent_mod
from core import clock


class TestNowLocal:

    def test_honors_user_timezone(self, monkeypatch):
        monkeypatch.setenv("USER_TIMEZONE", "Asia/Tokyo")
        tokyo = clock.now_local()
        monkeypatch.setenv("USER_TIMEZONE", "America/Los_Angeles")
        la = clock.now_local()
        # Tokyo is 16-17h ahead of LA depending on DST; never equal.
        assert abs((tokyo - la).total_seconds() - 16 * 3600) <= 3600 + 5

    def test_blank_env_falls_back_to_default(self, monkeypatch):
        monkeypatch.setenv("USER_TIMEZONE", "")
        assert clock.get_timezone_name() == clock.DEFAULT_TIMEZONE
        clock.now_local()  # must not raise

    def test_unknown_timezone_degrades_instead_of_raising(self, monkeypatch):
        monkeypatch.setenv("USER_TIMEZONE", "Not/AZone")
        assert isinstance(clock.now_local(), datetime)

    def test_result_is_naive_so_it_mixes_with_stored_timestamps(self):
        n = clock.now_local()
        assert n.tzinfo is None
        n - datetime.now()  # would raise TypeError if aware


class TestQuietHoursUseTheBossClock:

    def _agent(self):
        cls = next(getattr(agent_mod, n) for n in dir(agent_mod)
                   if isinstance(getattr(agent_mod, n), type)
                   and hasattr(getattr(agent_mod, n), "_is_quiet_hours"))
        return cls.__new__(cls)

    def test_3am_boss_time_is_quiet_whatever_the_server_says(self):
        with mock.patch.object(agent_mod, "now_local", return_value=datetime(2026, 12, 15, 3, 0)):
            assert self._agent()._is_quiet_hours() is True

    def test_8pm_boss_time_is_not_quiet(self):
        """What a UTC host used to get wrong: 8pm Eastern is 1am UTC."""
        with mock.patch.object(agent_mod, "now_local", return_value=datetime(2026, 12, 15, 20, 0)):
            assert self._agent()._is_quiet_hours() is False
