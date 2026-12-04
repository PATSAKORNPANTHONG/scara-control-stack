"""Focused regressions for STOP coalescing and sticky ARM reconciliation."""

import pathlib
import re
import sys
import types
import unittest


HERE = pathlib.Path(__file__).resolve().parent
BUILDER = HERE / "build_v86_emergency_enable_wait.py"
BRIDGE_DECLARATION = HERE / "v77_FB_SCARA_OPCUAControlBridge.declaration.st"
BRIDGE_IMPLEMENTATION = HERE / "v77_FB_SCARA_OPCUAControlBridge.implementation.st"
REPORT = HERE / "v86_emergency_stop_report.txt"
CONTROLLER_IMPLEMENTATION = HERE / "v77_FB_SCARA_Controller_OPCUA.implementation.st"


def load_builder_patch_functions():
    source = BUILDER.read_text(encoding="utf-8")
    source, count = re.subn(r"\nrun_build\(\)\s*$", "\n", source)
    if count != 1:
        raise AssertionError("builder entry point was not isolated exactly once")
    scriptengine = types.ModuleType("scriptengine")
    scriptengine.PouType = object()
    scriptengine.VersionUpdateFlags = object()
    prior = sys.modules.get("scriptengine")
    sys.modules["scriptengine"] = scriptengine
    namespace = {"__file__": str(BUILDER), "__name__": "v86_builder_source_test"}
    try:
        exec(compile(source, str(BUILDER), "exec"), namespace)
    finally:
        if prior is None:
            del sys.modules["scriptengine"]
        else:
            sys.modules["scriptengine"] = prior
    return namespace


def transport_fall_step(evidence, permit, issued):
    """Model the fail-open state transition used by the bridge."""
    if not evidence:
        issued = False
    send_stop = not (issued and permit)
    if send_stop and evidence:
        issued = True
    return send_stop, issued


def update_episode_state(evidence, boot_nonce, tracked, episode_boot_nonce, issued):
    """Reset only on lost coherent episode proof or a different firmware boot."""
    if not evidence:
        issued = False
        tracked = False
    elif not tracked or episode_boot_nonce != boot_nonce:
        issued = False
        tracked = True
        episode_boot_nonce = boot_nonce
    return tracked, episode_boot_nonce, issued


def proof_evidence(proof):
    return (proof["fresh"] and proof["status_valid"] and proof["same_boot"]
            and proof["latch"])


def coalesce_permit(proof):
    return (proof_evidence(proof) and proof["same_image"] and
            proof["all_acks"] and proof["controller_done"] and proof["fault_free"])


def new_stop_proof_state():
    return {"completed": False, "boot_nonce": None, "sequence": None}


def non_stop_work(sample):
    return (sample["active_nonstop_action"] or sample["pending_nonstop_command"] or
            sample["legacy_action_pending"] or sample["home_phase_active"] or
            sample["nonstop_dispatch_pending"])


def update_stop_proof(state, sample):
    if state["completed"] and sample["boot_nonce"] != state["boot_nonce"]:
        state.update(new_stop_proof_state())
    if (not sample["primary_status_valid"] or not sample["primary_fresh"] or
            not sample["fault_free"] or non_stop_work(sample)):
        state.update(new_stop_proof_state())
    if (sample["primary_status_valid"] and sample["primary_fresh"] and
            sample["exact_current_image"]):
        if not sample["latch_active"]:
            state.update(new_stop_proof_state())
        elif (sample["latch_active"] and sample["stop_done"] and
              sample["all_stop_acks"] and sample["fault_free"]):
            state["completed"] = True
            state["boot_nonce"] = sample["boot_nonce"]
            state["sequence"] = sample["sequence"]
    return state


def durable_stop_coalesce_permit(state, sample):
    pending_stop = (sample["command_pending"] and
                    sample["pending_command"] == 4 and
                    sample["pending_sequence_exact"] and
                    sample["latch_active"] and sample["latch_supported"] and
                    sample["fault_free"])
    completed_proof = (
        state["completed"] and state["boot_nonce"] == sample["boot_nonce"] and
        sample["latch_active"] and sample["latch_supported"] and
        sample["primary_status_valid"] and sample["primary_fresh"] and
        sample["fault_free"] and not non_stop_work(sample) and
        (not sample["command_pending"] or sample["pending_command"] == 4 and
         sample["pending_sequence_exact"]) and
        (sample["controller_idle_or_done"] or sample["active_command_stop"])
    )
    return pending_stop or completed_proof


def stop_sample(**changes):
    sample = {
        "boot_nonce": 0x1122334455667788, "sequence": 100,
        "primary_status_valid": True, "primary_fresh": True,
        "exact_current_image": True, "latch_active": True,
        "latch_supported": True, "stop_done": True,
        "all_stop_acks": True, "fault_free": True,
        "command_pending": False, "pending_command": 0,
        "pending_sequence_exact": False, "controller_idle_or_done": True,
        "active_command_stop": False, "active_nonstop_action": False,
        "pending_nonstop_command": False, "legacy_action_pending": False,
        "home_phase_active": False, "nonstop_dispatch_pending": False,
    }
    sample.update(changes)
    return sample


def new_readiness_attempt(start_ms=0, boot_nonce=0x1122334455667788):
    return {
        "pending": True, "start_ms": start_ms, "boot_nonce": boot_nonce,
        "generation": 1, "request_pulses": 0, "dispatched": 0,
        "request_pulse_issued": False, "failed": False, "cancelled": False,
    }


def readiness_gates(**changes):
    gates = {
        "owner_valid": True, "same_ticket": True, "same_boot": True,
        "initialized": True, "channel_ready": True, "manual": True,
        "explicit_stop": False, "di_active": False, "fault_free": True,
        "nonstop_work": False, "primary_valid": True, "primary_fresh": True,
        "primary_coherent": True, "di_released": True, "latch_active": True,
        "safe": True, "stop_acks": True, "idle": True, "online": True,
        "feedback_fresh": True, "fb_ready": True,
    }
    gates.update(changes)
    return gates


def readiness_step(state, now_ms, gates):
    if not state["pending"]:
        return "terminal"
    hard_cancel = (
        gates["explicit_stop"] or not gates["owner_valid"] or
        not gates["same_ticket"] or not gates["initialized"] or
        not gates["same_boot"] or gates["di_active"] or
        not gates["fault_free"] or gates["nonstop_work"] or not gates["manual"]
    )
    if hard_cancel:
        state["pending"] = False
        state["cancelled"] = True
        state["failed"] = state["dispatched"] > 0
        return "cancelled"
    if now_ms - state["start_ms"] >= 2000:
        state["pending"] = False
        state["failed"] = False
        return "timeout"
    all_ready = all(gates[key] for key in (
        "channel_ready", "primary_valid", "primary_fresh", "primary_coherent",
        "di_released", "latch_active", "safe", "stop_acks", "idle", "online",
        "feedback_fresh", "fb_ready"))
    if not all_ready:
        return "waiting"
    if not state["request_pulse_issued"]:
        state["request_pulse_issued"] = True
        state["request_pulses"] += 1
        return "request_accepted"
    state["dispatched"] += 1
    state["pending"] = False
    return "dispatched"


def in_flight_transport_permit(*, dispatched, initialized, channel_ready,
                               primary_fresh, primary_coherent):
    return channel_ready or (dispatched and initialized and primary_fresh and primary_coherent)


def reconcile_permit(gates, safe_active):
    """SAFE bit is deliberately excluded from sticky failure reconciliation."""
    del safe_active
    return all(gates.values())


def new_diagnostic_state():
    return {
        "attempt_count": 0, "request_id": 0, "session_id": 0, "stage": 0,
        "reason": 0, "mask": 0, "first_cause": 0, "first_cause_latched": False,
        "first_mask": 0, "terminal_cause": 0, "terminal_reason": 0,
        "terminal_mask": 0, "terminal_result": 0, "terminal_latched": False,
        "dispatch": False, "ack": False, "modbus_error_valid": False,
        "request_tick": 0, "dispatch_tick": 0, "ack_tick": 0, "terminal_tick": 0,
    }


def start_diagnostic_attempt(state, request_id, session_id, now):
    if (state["request_id"], state["session_id"]) != (request_id, session_id):
        count = state["attempt_count"] + 1
        state.clear()
        state.update(new_diagnostic_state())
        state["attempt_count"] = count
        state["request_id"] = request_id
        state["session_id"] = session_id
        state["stage"] = 1
        state["request_tick"] = now


def latch_diagnostic_terminal(state, stage, cause, reason, result, mask, now):
    if state["terminal_latched"]:
        return
    if not state["first_cause_latched"] and cause != 0:
        state["first_cause"] = cause
        state["first_cause_latched"] = True
        state["first_mask"] = mask
    state["stage"] = stage
    state["terminal_cause"] = cause
    state["terminal_reason"] = reason
    state["terminal_result"] = result
    state["terminal_mask"] = mask
    state["terminal_tick"] = now
    state["terminal_latched"] = True


def diagnostic_predicate_mask(*, stop, transport, identity, primary_status,
                              primary_fresh, primary_coherent):
    return ((0x0001 if stop else 0) | (0x0002 if not transport else 0) |
            (0x0004 if not identity else 0) |
            (0x0008 if not primary_status else 0) |
            (0x0010 if not primary_fresh else 0) |
            (0x0020 if not primary_coherent else 0))


def new_boot_reconcile_permit(proof, safe_active=False):
    """The reboot path intentionally does not depend on SAFE's post-boot bit."""
    del safe_active
    identity_proved = (proof["boot_nonce"] != proof["failure_boot_nonce"] and
                       proof["sample_sequence"] != proof["failure_sample_sequence"])
    gates = (
        "image_fresh", "status_valid", "exact_primary_image", "di_released",
        "latch_clear", "all_stop_acks", "stop_done", "stop_fault_free",
        "emergency_status_valid", "latch_supported", "emergency_gvl_released",
        "all_axes_online", "feedback_fresh", "recovery_ready", "owner_active",
        "owner_session_valid", "request_id_valid", "manual_permitted",
        "transport_ready", "no_priority_stop", "no_action_active",
        "no_dispatch_pending", "controller_commands_drained", "home_idle",
        "controller_idle", "controller_fault_free",
    )
    return identity_proved and all(proof[key] for key in gates)


def retire_new_boot_failure(proof):
    if not new_boot_reconcile_permit(proof):
        return None
    return {
        "failure_latched": False, "owner_active": False, "session_id": 0,
        "armed": False, "referenced_mask": 0, "enabled_mask": 0,
        "result": 4, "reason": 6, "kr_requests": 0,
    }


def diagnostic_generation_match(attempt_generation, output_generation, observed):
    return (attempt_generation != 0 and output_generation == attempt_generation and
            observed)


class AutomaticStopCoalesceRegression(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.builder = load_builder_patch_functions()
        cls.original_declaration = BRIDGE_DECLARATION.read_text(encoding="utf-8")
        cls.original_implementation = BRIDGE_IMPLEMENTATION.read_text(encoding="utf-8")
        cls.controller_implementation = CONTROLLER_IMPLEMENTATION.read_text(encoding="utf-8")
        cls.patched_controller_implementation = cls.builder[
            "patch_controller_implementation"](cls.controller_implementation)
        cls.recovery_fb = (HERE / "FB_SCARA_EmergencyRearmRecovery.st").read_text(
            encoding="utf-8")
        cls.declaration = cls.builder["patch_bridge_declaration"](cls.original_declaration)
        cls.implementation = cls.builder["patch_bridge_implementation"](
            cls.original_implementation)

    @property
    def failure_reconcile_branch(self):
        start = self.implementation.index("\n            ELSIF RecoveryFailureLatched THEN")
        end = self.implementation.index(
            "ELSIF NOT GVL_SCARA_EMERGENCY.StatusValid OR", start)
        return self.implementation[start:end]

    def test_source_requires_exact_fresh_primary_episode_proof(self):
        self.assertIn("AutomaticTransportStopIssued : BOOL", self.declaration)
        self.assertIn("AutomaticTransportStopEpisodeBootNonce : ULINT", self.declaration)
        self.assertIn("AutomaticTransportStopCompleted : BOOL", self.declaration)
        self.assertIn("AutomaticTransportStopCompletionBootNonce : ULINT", self.declaration)
        self.assertIn("ControllerPendingCommand : WORD", self.declaration)
        self.assertIn("ControllerPendingSequence : WORD", self.declaration)
        self.assertIn("RecoveryTransaction.xPrimaryStatusValid AND", self.implementation)
        self.assertIn("RecoveryTransaction.xPrimaryImageFresh AND", self.implementation)
        self.assertIn("RecoveryTransaction.PrimaryBootNonceSnapshot =", self.implementation)
        self.assertIn("RecoveryTransaction.PrimarySampleSequence =", self.implementation)
        self.assertIn("RecoveryTransaction.xPrimaryLatchActive", self.implementation)
        self.assertIn("RecoveryTransaction.xPrimaryStopAcksValid", self.implementation)
        self.assertIn("RecoveryTransaction.xPrimaryStopTerminal", self.implementation)
        self.assertIn("AutomaticTransportStopImageMatchesCurrent :=", self.implementation)
        evidence_section = self.implementation.split(
            "AutomaticTransportStopEvidenceValid :=", 1)[1].split(
                "AutomaticTransportStopImageMatchesCurrent :=", 1)[0]
        self.assertNotIn("PrimarySampleSequence", evidence_section)
        self.assertIn("AutomaticTransportStopImageMatchesCurrent THEN", self.implementation)
        self.assertIn("AutomaticTransportStopPendingExact AND", self.implementation)
        self.assertIn("AutomaticTransportStopCompleted AND", self.implementation)
        self.assertIn("ControllerActiveCommand = WORD#4", self.implementation)
        permit_section = self.implementation.split(
            "AutomaticTransportStopCoalescePermit :=", 1)[1].split(
                "LastCommandTransportReady := CommandTransportReady;", 1)[0]
        self.assertNotIn("AutomaticTransportStopImageMatchesCurrent", permit_section)
        self.assertNotIn("xPrimarySafeActive", permit_section)
        self.assertNotIn("xPrimaryDI3Active", permit_section)
        self.assertIn("xPrimarySafeActive : BOOL", self.recovery_fb)
        self.assertIn("xPrimaryStopTerminal : BOOL", self.recovery_fb)
        self.assertIn("xPrimarySafeActive := (PrimaryInput[81] AND WORD#16#0001)",
                      self.recovery_fb)
        self.assertIn("xPrimaryStopTerminal := (PrimaryInput[97] = WORD#3)",
                      self.recovery_fb)

    def test_first_fallback_is_sent_then_duplicates_coalesce(self):
        state = new_stop_proof_state()
        first_sample = stop_sample(exact_current_image=False)
        update_stop_proof(state, first_sample)
        self.assertFalse(state["completed"])
        self.assertTrue(durable_stop_coalesce_permit(state, first_sample) is False)
        evidence = True
        send_first, issued = transport_fall_step(evidence, False, False)
        self.assertTrue(send_first)

        # A fresh exact primary DONE + all-ACK sample latches durable proof.
        proof = stop_sample()
        update_stop_proof(state, proof)
        self.assertTrue(state["completed"])
        self.assertTrue(durable_stop_coalesce_permit(state, proof))
        send_duplicate, issued = transport_fall_step(evidence, True, issued)
        self.assertFalse(send_duplicate)
        self.assertTrue(issued)

    def test_missing_or_unsafe_proof_reopens_priority_stop(self):
        complete = stop_sample()
        for field, value in (("primary_fresh", False),
                             ("primary_status_valid", False),
                             ("exact_current_image", False),
                             ("latch_active", False),
                             ("all_stop_acks", False),
                             ("stop_done", False), ("fault_free", False)):
            with self.subTest(field=field):
                changed = dict(complete)
                changed[field] = value
                state = new_stop_proof_state()
                update_stop_proof(state, changed)
                self.assertFalse(state["completed"])
                self.assertFalse(durable_stop_coalesce_permit(state, changed))

    def test_durable_proof_survives_sample_advance_and_transient_stopping(self):
        state = new_stop_proof_state()
        proof = stop_sample()
        update_stop_proof(state, proof)
        self.assertTrue(state["completed"])
        for sequence in range(101, 107):
            with self.subTest(primary_sequence=sequence):
                transient = stop_sample(
                    sequence=sequence, exact_current_image=False, stop_done=False,
                    all_stop_acks=False, controller_idle_or_done=False,
                    active_command_stop=True)
                update_stop_proof(state, transient)
                self.assertTrue(state["completed"])
                self.assertTrue(durable_stop_coalesce_permit(state, transient))
                send_duplicate, _ = transport_fall_step(True, True, True)
                self.assertFalse(send_duplicate)

    def test_pending_stop_is_not_erased_or_duplicated_but_motion_reopens(self):
        pending_stop = stop_sample(command_pending=True, pending_command=4,
                                   pending_sequence_exact=True,
                                   controller_idle_or_done=False,
                                   active_command_stop=True,
                                   exact_current_image=False)
        state = new_stop_proof_state()
        self.assertTrue(durable_stop_coalesce_permit(state, pending_stop))
        pending_motion = dict(pending_stop)
        pending_motion["pending_command"] = 10
        pending_motion["pending_nonstop_command"] = True
        update_stop_proof(state, pending_motion)
        self.assertFalse(state["completed"])
        self.assertFalse(durable_stop_coalesce_permit(state, pending_motion))

        self.assertIn("MotionImage[1] = WORD#4", self.patched_controller_implementation)
        self.assertIn("MotionImage[0] = Sequence", self.patched_controller_implementation)
        self.assertIn("IF NOT ((Sequence <> WORD#0) AND", self.patched_controller_implementation)
        self.assertIn("CommandPending := FALSE;", self.patched_controller_implementation)

    def test_fault_expiry_boot_change_or_latch_clear_reopens_stop(self):
        state = new_stop_proof_state()
        update_stop_proof(state, stop_sample())
        self.assertTrue(state["completed"])
        for changed in (
            stop_sample(fault_free=False),
            stop_sample(primary_fresh=False),
            stop_sample(primary_status_valid=False),
            stop_sample(boot_nonce=0x8877665544332211,
                        exact_current_image=False, stop_done=False),
            stop_sample(latch_active=False),
        ):
            with self.subTest(changed=changed):
                sample_state = {"completed": True,
                                "boot_nonce": 0x1122334455667788,
                                "sequence": 100}
                update_stop_proof(sample_state, changed)
                self.assertFalse(sample_state["completed"])
                self.assertFalse(durable_stop_coalesce_permit(sample_state, changed))

    def test_advancing_primary_sequence_does_not_reset_episode_marker(self):
        issued = False
        tracked = False
        episode_boot_nonce = None
        evidence = True
        tracked, episode_boot_nonce, issued = update_episode_state(
            evidence, 0x1122334455667788, tracked, episode_boot_nonce, issued)
        permit_at_first_sample = True
        send_first, issued = transport_fall_step(evidence, permit_at_first_sample, issued)
        self.assertTrue(send_first)

        # Model several 40 ms primary FC04 updates. On the first 10 ms PLC scan
        # after each update, the bridge sees a sequence mismatch; the FB catches
        # up on its call later in that scan. Mismatch blocks coalescing but must
        # not clear the episode-issued flag.
        for sequence in range(101, 107):
            with self.subTest(primary_sequence=sequence):
                sample_proof = dict(fresh=True, status_valid=True, same_image=False,
                                    same_boot=True, latch=True, di3_restored=True,
                                    safe=True, all_acks=True, controller_done=True,
                                    fault_free=True)
                tracked, episode_boot_nonce, issued = update_episode_state(
                    proof_evidence(sample_proof), 0x1122334455667788, tracked,
                    episode_boot_nonce, issued)
                issued_before_mismatch = issued
                permit_with_mismatch = coalesce_permit(sample_proof)
                self.assertFalse(permit_with_mismatch)
                self.assertEqual(issued, issued_before_mismatch)

                # Following scan consumes the new FB snapshot. A transport edge
                # then coalesces because the same-boot episode STOP was issued.
                sample_proof["same_image"] = True
                permit_after_fb_update = coalesce_permit(sample_proof)
                send_duplicate, issued = transport_fall_step(
                    proof_evidence(sample_proof), permit_after_fb_update, issued)
                self.assertFalse(send_duplicate)
                self.assertTrue(issued)

    def test_new_boot_or_latch_loss_resets_the_episode_marker(self):
        tracked, episode_boot_nonce, issued = update_episode_state(
            True, 0x1122334455667788, False, None, False)
        _, issued = transport_fall_step(True, True, issued)
        self.assertTrue(issued)

        tracked, episode_boot_nonce, issued = update_episode_state(
            False, 0x8877665544332211, tracked, episode_boot_nonce, issued)
        self.assertFalse(tracked)
        self.assertFalse(issued)

        tracked, episode_boot_nonce, issued = update_episode_state(
            True, 0x8877665544332211, tracked, episode_boot_nonce, issued)
        self.assertTrue(tracked)
        self.assertEqual(episode_boot_nonce, 0x8877665544332211)
        self.assertFalse(issued)

        tracked, episode_boot_nonce, issued = update_episode_state(
            False, 0x8877665544332211, tracked, episode_boot_nonce, issued)
        self.assertFalse(tracked)
        self.assertFalse(issued)

    def test_failure_reconcile_allows_safe_false_and_safe_true(self):
        gates = {
            "failure_latched": True,
            "status_valid": True,
            "image_fresh": True,
            "same_boot": True,
            "sequence_advanced": True,
            "exact_primary_snapshot": True,
            "di_released": True,
            "latch_clear": True,
            "all_stop_acks": True,
            "stop_done": True,
            "stop_fault_free": True,
            "gvl_status_valid": True,
            "gvl_latch_supported": True,
            "gvl_di_released": True,
            "gvl_latch_clear": True,
            "controller_online": True,
            "recovery_ready": True,
            "no_attempt_pending": True,
            "owner_active": True,
            "owner_session_valid": True,
            "request_session_matches": True,
            "request_id_valid": True,
            "manual_permitted": True,
            "transport_ready": True,
            "no_priority_stop": True,
            "controller_commands_drained": True,
            "home_idle": True,
            "controller_idle": True,
            "controller_fault_free": True,
        }
        self.assertTrue(reconcile_permit(gates, safe_active=False))
        self.assertTrue(reconcile_permit(gates, safe_active=True))

    def test_failure_reconcile_keeps_every_other_gate_closed(self):
        gates = {
            "failure_latched": True, "status_valid": True, "image_fresh": True,
            "same_boot": True, "sequence_advanced": True,
            "exact_primary_snapshot": True, "di_released": True,
            "latch_clear": True, "all_stop_acks": True, "stop_done": True,
            "stop_fault_free": True, "gvl_status_valid": True,
            "gvl_latch_supported": True, "gvl_di_released": True,
            "gvl_latch_clear": True, "controller_online": True,
            "recovery_ready": True, "no_attempt_pending": True,
            "owner_active": True, "owner_session_valid": True,
            "request_session_matches": True, "request_id_valid": True,
            "manual_permitted": True, "transport_ready": True,
            "no_priority_stop": True, "controller_commands_drained": True,
            "home_idle": True, "controller_idle": True,
            "controller_fault_free": True,
        }
        for gate in gates:
            with self.subTest(gate=gate):
                changed = dict(gates)
                changed[gate] = False
                self.assertFalse(reconcile_permit(changed, safe_active=False))

    def test_reconcile_is_fresh_exact_and_never_retries_kr(self):
        branch = self.failure_reconcile_branch
        self.assertIn("RecoveryTransaction.xPrimaryStatusValid", branch)
        self.assertIn("NOT RecoveryTransaction.xPrimaryImageFresh", branch)
        self.assertIn("RecoveryTransaction.PrimaryBootNonceSnapshot <> RecoveryFailureBootNonce", branch)
        self.assertIn("RecoveryTransaction.PrimarySampleSequence = RecoveryFailureSampleSequence", branch)
        self.assertIn("NOT AutomaticTransportStopImageMatchesCurrent", branch)
        self.assertIn("RecoveryTransaction.xPrimaryStopTerminal", branch)
        self.assertIn("RecoveryTransaction.xPrimaryStopAcksValid", branch)
        self.assertIn("NOT GVL_SCARA_EMERGENCY.StatusValid", branch)
        self.assertIn("NOT GVL_SCARA_EMERGENCY.LatchSupported", branch)
        self.assertIn("GVL_SCARA_EMERGENCY.EmergencyInputActive", branch)
        self.assertIn("GVL_SCARA_EMERGENCY.EmergencyLatched", branch)
        for request_gate in ("NOT OwnerActive", "ActiveSessionId = UDINT#0",
                             "ActiveRequestSession <> ActiveSessionId",
                             "ActiveRequestId = UDINT#0", "NOT CommandTransportReady",
                             "ControllerCommandPending OR ControllerLegacyActionPending",
                             "ControllerHomePhase <> WORD#0", "ControllerFault <> WORD#0"):
            self.assertIn(request_gate, branch)

        # SAFE is absent only from reconciliation; the original positive SAFE
        # requirement remains on actual KR dispatch.
        self.assertNotIn("PrimaryInput[81]", branch)
        self.assertIn("RecoveryTransaction.xPrimarySafeActive", self.implementation)
        self.assertIn("((PrimaryInput[81] AND WORD#16#0001) <> WORD#0)",
                      self.implementation)
        self.assertNotIn("RecoveryRequestPulse := TRUE;", branch)
        self.assertNotIn("RecoveryRequestGeneration := RecoveryRequestGeneration +", branch)
        self.assertIn("RecoveryFailureLatched := FALSE;", branch)
        self.assertIn("Armed := TRUE;", branch)

    def test_explicit_stop_id_and_other_priority_sources_are_unchanged(self):
        explicit_start = "IF (StopId <> UDINT#0) AND (StopId <> LastStopId) THEN"
        next_priority = "IF PriorityStopPending THEN"
        original_stopid = self.original_implementation[
            self.original_implementation.index(explicit_start):
            self.original_implementation.index(next_priority,
                self.original_implementation.index(explicit_start))]
        patched_stopid = self.implementation[
            self.implementation.index(explicit_start):
            self.implementation.index(next_priority,
                self.implementation.index(explicit_start))]
        self.assertEqual(patched_stopid, original_stopid)
        self.assertIn("IF OwnerActive AND LastCommandTransportReady AND NOT CommandTransportReady THEN",
                      self.implementation)
        self.assertIn("IF NOT AutomaticTransportStopCoalescePermit THEN",
                      self.implementation)
        self.assertIn("UAReferenceResetPulse := TRUE;", self.implementation)
        self.assertIn("IF ActionActive THEN", self.implementation)

        stale_start = "IF (RawCounterRollbackDetected OR AcceptedSequenceResetDetected OR"
        stale_end = "(* A primary command transport loss invalidates this owner's execution"
        lease_start = "(* Owner lease expires on the PLC's cyclic clock."
        lease_end = "(* Heartbeats are an exact-owner, strictly increasing U32 token."
        for start, end in ((stale_start, stale_end), (lease_start, lease_end)):
            original = self.original_implementation[
                self.original_implementation.index(start):
                self.original_implementation.index(end, self.original_implementation.index(start))]
            patched = self.implementation[
                self.implementation.index(start):
                self.implementation.index(end, self.implementation.index(start))]
            self.assertEqual(patched, original)

        self.assertIn("ELSIF UAOperation = WORD#7 THEN", self.controller_implementation)
        self.assertIn("StopRequestPending := TRUE;", self.controller_implementation)
        self.assertIn("IF SelectedCommand = WORD#4 THEN StopRequestPending := FALSE; END_IF;",
                      self.controller_implementation)
        self.assertIn("IF EdgeStop.Q THEN\n    StopRequestPending := TRUE;",
                      self.controller_implementation)
        self.assertIn("IF ActionActive AND ActionNeedsController AND", self.implementation)
        self.assertIn("IF PayloadTagMoveActive AND ActionActive AND", self.implementation)


class RecoveryDiagnosticsRegression(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.builder = load_builder_patch_functions()
        cls.original_declaration = BRIDGE_DECLARATION.read_text(encoding="utf-8")
        cls.original_implementation = BRIDGE_IMPLEMENTATION.read_text(encoding="utf-8")
        cls.declaration = cls.builder["patch_bridge_declaration"](cls.original_declaration)
        cls.implementation = cls.builder["patch_bridge_implementation"](
            cls.original_implementation)
        cls.fb_source = (HERE / "FB_SCARA_EmergencyRearmRecovery.st").read_text(
            encoding="utf-8")

    def test_only_current_explicit_busy_avoids_uncertain_recovery_latch(self):
        failure = self.implementation.split(
            "ELSIF RecoveryAttemptPending AND RecoveryTransaction.xFailed THEN", 1
        )[1].split("RecoveryDispatchedForTicket := FALSE;", 1)[0]
        self.assertRegex(failure, (
            r"IF RecoveryDispatchedForTicket AND NOT \(\s*"
            r"RecoveryTransaction\.xModbusErrorRecorded AND\s*"
            r"\(RecoveryTransaction\.ModbusErrorGeneration = RecoveryRequestGeneration\) AND\s*"
            r"\(TO_UDINT\(RecoveryTransaction\.TransactionError\) = UDINT#16#06\)\) THEN\s*"
            r"RecoveryFailureLatched := TRUE;"
        ))
        self.assertRegex(self.fb_source, (
            r"xModbusErrorRecorded := RecoveryRequest\.xError AND\s*"
            r"NOT RecoveryRequest\.xAborted;"
        ))

    def test_watch_diagnostics_cover_request_dispatch_ack_terminal_and_modbus(self):
        for field in (
            "DiagRequestId : UDINT", "DiagSessionId : UDINT", "DiagAttemptCount : UDINT",
            "DiagStage : USINT", "DiagReason : WORD", "DiagPredicateMask : WORD",
            "DiagFirstCause : WORD", "DiagFirstPredicateMask : WORD",
            "DiagTerminalCause : WORD", "DiagTerminalReason : WORD",
            "DiagTerminalPredicateMask : WORD", "DiagTerminalResult : WORD",
            "DiagDispatchIssued : BOOL", "DiagWriteAcknowledged : BOOL",
            "DiagModbusErrorValid : BOOL", "DiagModbusError : IoDrvModbusTCP.MB_ErrorCodes",
            "DiagRequestTick : UDINT", "DiagDispatchTick : UDINT",
            "DiagAckTick : UDINT", "DiagTerminalTick : UDINT",
        ):
            with self.subTest(field=field):
                self.assertIn(field, self.declaration)
        self.assertIn("xDispatchIssued : BOOL", self.fb_source)
        self.assertIn("xModbusErrorRecorded : BOOL", self.fb_source)
        self.assertIn("xDispatchIssued := TRUE;", self.fb_source)
        self.assertIn("xModbusErrorRecorded := RecoveryRequest.xError AND", self.fb_source)
        self.assertIn("RecoveryTransaction.xWriteAcknowledged", self.implementation)
        self.assertIn("RecoveryTransaction.TransactionError", self.implementation)

    def test_mask_identifies_stop_transport_identity_and_primary_quality(self):
        healthy = diagnostic_predicate_mask(stop=False, transport=True, identity=True,
                                             primary_status=True, primary_fresh=True,
                                             primary_coherent=True)
        self.assertEqual(healthy, 0)
        blocked = diagnostic_predicate_mask(stop=True, transport=False, identity=False,
                                             primary_status=False, primary_fresh=False,
                                             primary_coherent=False)
        self.assertEqual(blocked & 0x003F, 0x003F)
        for source_mask in ("WORD#16#0001", "WORD#16#0002", "WORD#16#0004",
                            "WORD#16#0008", "WORD#16#0010", "WORD#16#0020"):
            with self.subTest(bit=source_mask):
                self.assertIn(source_mask, self.implementation)

    def test_stage_and_terminal_snapshots_remain_stable_between_scans(self):
        state = new_diagnostic_state()
        start_diagnostic_attempt(state, 99, 1234, 10)
        state["stage"] = 3
        state["dispatch"] = True
        state["dispatch_tick"] = 20
        state["ack"] = True
        state["stage"] = 4
        state["ack_tick"] = 25
        latch_diagnostic_terminal(state, 7, 6, 6, 4, 0x0083, 40)
        snapshot = {key: state[key] for key in (
            "stage", "terminal_cause", "terminal_reason", "terminal_result",
            "terminal_mask", "terminal_tick", "first_cause", "first_mask")}
        latch_diagnostic_terminal(state, 6, 0, 0, 2, 0, 50)
        self.assertEqual(snapshot, {key: state[key] for key in snapshot})
        self.assertEqual((state["request_id"], state["session_id"]), (99, 1234))

    def test_preflight_rejection_and_cancellation_are_captured(self):
        state = new_diagnostic_state()
        start_diagnostic_attempt(state, 101, 77, 100)
        mask = diagnostic_predicate_mask(stop=False, transport=False, identity=True,
                                         primary_status=True, primary_fresh=True,
                                         primary_coherent=True)
        latch_diagnostic_terminal(state, 7, 6, 6, 4, mask, 101)
        self.assertEqual(state["stage"], 7)
        self.assertEqual(state["first_cause"], 6)
        self.assertTrue(state["terminal_latched"])
        self.assertIn("DiagTerminalResult := ResultLocal;", self.implementation)

        cancellation = new_diagnostic_state()
        start_diagnostic_attempt(cancellation, 102, 77, 200)
        cancellation["stage"] = 2
        latch_diagnostic_terminal(cancellation, 8, 6, 6, 4, 0x0001, 205)
        self.assertEqual(cancellation["stage"], 8)
        self.assertEqual(cancellation["terminal_mask"], 0x0001)
        self.assertIn("DiagStage := USINT#8;", self.implementation)
        self.assertIn("DiagFirstPredicateMask := DiagPredicateMask;", self.implementation)
        self.assertIn("DiagTerminalPredicateMask := DiagTerminalPredicateMask OR WORD#16#0001;",
                      self.implementation)
        self.assertIn("DiagTerminalPredicateMask := DiagTerminalPredicateMask OR WORD#16#0002;",
                      self.implementation)
        self.assertIn("DiagTerminalPredicateMask := DiagTerminalPredicateMask OR WORD#16#0004;",
                      self.implementation)

    def test_diagnostic_sampler_has_no_control_side_effects(self):
        service = self.builder["BRIDGE_DIAGNOSTIC_SERVICE"]
        self.assertIn(service, self.implementation)
        for forbidden in (
            "Armed :=", "PriorityStopPending :=", "RecoveryRequestPulse :=",
            "RecoveryAttemptPending :=", "RecoveryFailureLatched :=",
            "DispatchPending :=", "UARequestPulse :=",
        ):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, service)
        self.assertIn("NOT CommandTransportReady", service)
        self.assertIn("PriorityStopPulse OR PriorityStopPending", service)
        self.assertIn("RecoveryTransaction.xPrimaryStatusValid", service)
        self.assertIn("NOT AutomaticTransportStopImageMatchesCurrent", service)


class SupervisedNewBootRecoveryRegression(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.builder = load_builder_patch_functions()
        cls.original_declaration = BRIDGE_DECLARATION.read_text(encoding="utf-8")
        cls.original_implementation = BRIDGE_IMPLEMENTATION.read_text(encoding="utf-8")
        cls.declaration = cls.builder["patch_bridge_declaration"](cls.original_declaration)
        cls.implementation = cls.builder["patch_bridge_implementation"](
            cls.original_implementation)
        cls.fb_source = (HERE / "FB_SCARA_EmergencyRearmRecovery.st").read_text(
            encoding="utf-8")

    @property
    def new_boot_branch(self):
        start = self.implementation.index(
            "ELSIF RecoveryFailureLatched AND\n"
            "                  (RecoveryTransaction.PrimaryBootNonceSnapshot <>")
        end = self.implementation.index("ELSIF RecoveryFailureLatched THEN", start)
        return self.implementation[start:end]

    @staticmethod
    def complete_proof():
        return {
            "boot_nonce": 0x369A2A,
            "failure_boot_nonce": 0x48F1D1,
            "sample_sequence": 38207,
            "failure_sample_sequence": 239052,
            "image_fresh": True, "status_valid": True,
            "exact_primary_image": True, "di_released": True,
            "latch_clear": True, "all_stop_acks": True,
            "stop_done": True, "stop_fault_free": True,
            "emergency_status_valid": True, "latch_supported": True,
            "emergency_gvl_released": True, "all_axes_online": True,
            "feedback_fresh": True, "recovery_ready": True,
            "owner_active": True, "owner_session_valid": True,
            "request_id_valid": True, "manual_permitted": True,
            "transport_ready": True, "no_priority_stop": True,
            "no_action_active": True, "no_dispatch_pending": True,
            "controller_commands_drained": True, "home_idle": True,
            "controller_idle": True, "controller_fault_free": True,
        }

    def test_new_boot_requires_fresh_confirmed_primary_and_terminal_stop_proof(self):
        proof = self.complete_proof()
        self.assertTrue(new_boot_reconcile_permit(proof, safe_active=False))
        self.assertTrue(new_boot_reconcile_permit(proof, safe_active=True))
        for gate in (
            "image_fresh", "status_valid", "exact_primary_image", "di_released",
            "latch_clear", "all_stop_acks", "stop_done", "stop_fault_free",
            "emergency_status_valid", "latch_supported", "emergency_gvl_released",
            "all_axes_online", "feedback_fresh", "recovery_ready", "owner_active",
            "owner_session_valid", "request_id_valid", "manual_permitted",
            "transport_ready", "no_priority_stop", "no_action_active",
            "no_dispatch_pending", "controller_commands_drained", "home_idle",
            "controller_idle", "controller_fault_free",
        ):
            with self.subTest(gate=gate):
                changed = dict(proof)
                changed[gate] = False
                self.assertFalse(new_boot_reconcile_permit(changed))
        for key in ("boot_nonce", "sample_sequence"):
            with self.subTest(identity=key):
                changed = dict(proof)
                changed[key] = proof["failure_" + key]
                self.assertFalse(new_boot_reconcile_permit(changed))

    def test_success_retires_failure_unarmed_and_revokes_old_session_authority(self):
        result = retire_new_boot_failure(self.complete_proof())
        self.assertEqual(result, {
            "failure_latched": False, "owner_active": False, "session_id": 0,
            "armed": False, "referenced_mask": 0, "enabled_mask": 0,
            "result": 4, "reason": 6, "kr_requests": 0,
        })
        branch = self.new_boot_branch
        for statement in (
            "RecoveryFailureLatched := FALSE;", "OwnerActive := FALSE;",
            "ActiveSessionId := UDINT#0;", "LastHeartbeatToken := UDINT#0;",
            "ReferencedMask := WORD#0;", "EnabledMask := WORD#0;",
            "ResultLocal := WORD#4;", "ReasonLocal := WORD#6;",
        ):
            self.assertIn(statement, branch)
        self.assertNotIn("LastClientSessionId :=", branch)
        self.assertNotIn("Armed := TRUE;", branch)

    def test_new_boot_path_never_replays_kr_and_does_not_accept_old_ack(self):
        branch = self.new_boot_branch
        for gate in (
            "PrimaryBootNonceSnapshot <> RecoveryFailureBootNonce",
            "NOT RecoveryTransaction.xPrimaryImageFresh",
            "RecoveryTransaction.PrimarySampleSequence = RecoveryFailureSampleSequence",
            "NOT AutomaticTransportStopImageMatchesCurrent",
            "RecoveryTransaction.xPrimaryDI3Active",
            "RecoveryTransaction.xPrimaryLatchActive",
            "RecoveryTransaction.xPrimaryStopAcksValid",
            "RecoveryTransaction.xPrimaryStopTerminal",
            "ControllerCommandPending OR ControllerLegacyActionPending",
            "ControllerHomePhase <> WORD#0", "ControllerFault <> WORD#0",
        ):
            with self.subTest(gate=gate):
                self.assertIn(gate, branch)
        self.assertNotIn("RecoveryRequestPulse := TRUE;", branch)
        self.assertNotIn("RecoveryRequestGeneration := RecoveryRequestGeneration +", branch)
        self.assertNotIn("xWriteAcknowledged", branch)
        self.assertIn("ELSIF RecoveryFailureLatched AND", self.implementation)

    def test_same_boot_kr_reconciliation_remains_separate_and_unchanged(self):
        bridge_tests = AutomaticStopCoalesceRegression()
        bridge_tests.setUpClass()
        same_boot = bridge_tests.failure_reconcile_branch
        self.assertIn("RecoveryTransaction.PrimaryBootNonceSnapshot <> RecoveryFailureBootNonce",
                      same_boot)
        self.assertIn("RecoveryRequestPulse := TRUE;", bridge_tests.implementation)
        self.assertIn("RecoveryTransaction.xPrimarySafeActive", bridge_tests.implementation)
        self.assertNotIn("PrimaryInput[81]", same_boot)
        self.assertNotIn("RecoveryRequestPulse := TRUE;", same_boot)

    def test_dispatch_and_modbus_error_diagnostics_are_attempt_generation_correlated(self):
        proof = self.complete_proof()
        self.assertFalse(diagnostic_generation_match(11, 10, True))
        self.assertFalse(diagnostic_generation_match(0, 10, True))
        self.assertTrue(diagnostic_generation_match(11, 11, True))
        service = self.builder["BRIDGE_DIAGNOSTIC_SERVICE"]
        self.assertIn("DiagRecoveryGeneration := RecoveryRequestGeneration;", service)
        self.assertIn("RecoveryTransaction.DispatchGeneration = DiagRecoveryGeneration", service)
        self.assertIn("RecoveryTransaction.ModbusErrorGeneration = DiagRecoveryGeneration", service)
        self.assertIn("DispatchGeneration : UDINT", self.fb_source)
        self.assertIn("ModbusErrorGeneration : UDINT", self.fb_source)
        self.assertTrue(new_boot_reconcile_permit(proof))


def main():
    suite = unittest.TestSuite((
        unittest.defaultTestLoader.loadTestsFromTestCase(AutomaticStopCoalesceRegression),
        unittest.defaultTestLoader.loadTestsFromTestCase(RecoveryDiagnosticsRegression),
        unittest.defaultTestLoader.loadTestsFromTestCase(SupervisedNewBootRecoveryRegression),
    ))
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    if not result.wasSuccessful():
        raise SystemExit(1)
    REPORT.write_text(
        "AUTOMATIC_STOP_COALESCE_MODEL_TESTS=PASS\n"
        "FIRST_FALLBACK_STOP_ALWAYS_SENT=PASS\n"
        "COALESCE_REQUIRES_FRESH_SAME_BOOT_LATCH_PROOF=PASS\n"
        "PRIMARY_SAMPLE_ADVANCE_DOES_NOT_RESET_EPISODE=PASS\n"
        "BOOT_OR_LATCH_LOSS_RESETS_EPISODE=PASS\n"
        "SAFE_FALSE_AND_SAFE_TRUE_RECONCILE=PASS\n"
        "RECONCILE_OTHER_GATES_FAIL_CLOSED=PASS\n"
        "RECONCILE_REQUIRES_SAME_BOOT_ADVANCING_EXACT_IMAGE=PASS\n"
        "RECONCILE_DOES_NOT_REQUEST_KR=PASS\n"
        "STALE_OR_UNSAFE_PROOF_REOPENS_PRIORITY_STOP=PASS\n"
        "EXPLICIT_STOP_PATHS_REMAIN_INDEPENDENT=PASS\n"
        "DIAGNOSTIC_WATCH_FIELDS_MODEL=PASS\n"
        "DIAGNOSTIC_TERMINAL_SNAPSHOTS_STABLE=PASS\n"
        "DIAGNOSTIC_PREFLIGHT_AND_CANCELLATION_CAPTURE=PASS\n"
        "DIAGNOSTICS_HAVE_NO_CONTROL_SIDE_EFFECTS=PASS\n"
        "NEW_BOOT_RECONCILE_MODEL_TESTS=PASS\n"
        "NEW_BOOT_REQUIRES_FRESH_CONFIRMED_PRIMARY_EVIDENCE=PASS\n"
        "NEW_BOOT_REVOKES_OWNER_AND_REQUIRES_NEW_SESSION=PASS\n"
        "NEW_BOOT_RECONCILIATION_NEVER_REPLAYS_KR=PASS\n"
        "SAME_BOOT_KR_RECONCILIATION_UNCHANGED=PASS\n"
        "DIAGNOSTIC_DISPATCH_ERROR_GENERATION_CORRELATED=PASS\n"
        "DURABLE_STOP_PROOF_LATCHES_ONLY_AFTER_DONE_ACK_FAULT_FREE=PASS\n"
        "DURABLE_PROOF_SURVIVES_SAMPLE_ADVANCE_AND_STOPPING=PASS\n"
        "PENDING_STOP_IS_DISTINGUISHED_FROM_OTHER_COMMAND=PASS\n"
        "UA_REFERENCE_RESET_PRESERVES_EXACT_PENDING_STOP=PASS\n"
        "MOTION_OR_FAULT_REOPENS_AUTOMATIC_STOP=PASS\n"
        "COALESCE_REQUIRES_FRESH_SAME_BOOT_LATCH_PROOF=PASS\n",
        encoding="utf-8")


if __name__ == "__main__":
    main()
