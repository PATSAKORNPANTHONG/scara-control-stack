# Direct Home 0.1.36 user failure — 2026-10-13

User reports Home still does not execute after installing0.1.36. Agent did not operate target.

Studio reports Home config command accepted for axis1, session1, sequences1/3/10, followed by cancellation before Home dispatch. Reasons: aggregate unsafe axis/session/input check, or service `home_config_stale`. Separate reported watchdog expiry occurs in `stop_timeout` with pending FC16 elapsed187ms, previous FC16 RTT63ms and last FC04 duration78ms. This is not evidence that CMD10 was sent.

PSoC log reports W5500 link down at9334651ms and stable at9335017ms (~366ms). Later connection events are not time-correlated to Studio config cancellations. No Home trace is present in supplied serial excerpt. Link failure and Home config freshness failure are tracked separately.

Investigation owners: executor_home_ui_stale (panel/event-order tests), executor_home_service_stale (service/timing regression), executor_home_firmware_check (read-only firmware scheduling/logger inspection), Senior (integration/evidence). No target operations authorized or performed. Preserve250ms lease and existing fault/STOP/session correlation.
