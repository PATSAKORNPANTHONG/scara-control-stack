#!/usr/bin/env python3
"""Record AO3 -> INA226 J1 -> AI3 measurements at 4, 12 and 20 mA."""

import argparse
import csv
from datetime import datetime
from pathlib import Path
from statistics import fmean, stdev
import time

from modbus_ai3_ina1_loopback_test import (
    GATEWAY_SAFE, ModbusTcp, READY_DAC, READY_INA1, SAFE_CURRENT_UA,
    read_snapshot, snapshot_healthy, status_healthy,
)

FULL_INPUT_COUNT = 125
DIRECT_LEASE_HR = 95
DIRECT_ARM = 0x4B41
DIRECT_DISARM = 0x4B44


def read_direct_frame(client):
    words = client.read_input(0, FULL_INPUT_COUNT)
    if words[80] not in (7, 8) or words[81] & 0x0420 != 0x0420:
        raise RuntimeError("firmware does not advertise the expected Direct/DI3 interface")
    if (
        words[14] & 3 != 3 or words[15] != 1
        or words[71] & 0x0009 != 0x0001 or words[90] > 100
        or not words[4] & 4 or words[81] & 0x0200
    ):
        raise RuntimeError("DI3 must be valid, released and unlatched")
    return words


def require_live_frame(client):
    words = read_direct_frame(client)
    if words[81] & GATEWAY_SAFE:
        raise RuntimeError("PSoC remains in SAFE or the Direct lease expired")
    return words


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="192.168.1.100")
    parser.add_argument("--port", type=int, default=502)
    parser.add_argument("--output", type=Path, default=Path("ao3_ina1_results"))
    parser.add_argument("--ina-only", action="store_true",
                        help="use AO3 and INA226 J1 without the AI3 reference load")
    parser.add_argument("--confirm-wiring", action="store_true",
                        help="confirm the analog loop is wired and isolated from motion loads")
    args = parser.parse_args()
    if not args.confirm_wiring:
        parser.error("confirm the isolated test wiring before using --confirm-wiring")

    folder = args.output / datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    folder.mkdir(parents=True, exist_ok=False)
    print(f"Results folder: {folder.resolve()}")
    client = None
    write_attempted = False
    direct_armed = False
    result = 0
    stage = "initial checks"
    try:
        for attempt in range(1, 4):
            try:
                client = ModbusTcp(args.host, args.port, 100)
                break
            except OSError as error:
                if attempt == 3:
                    raise RuntimeError(
                        f"TCP connect to {args.host}:{args.port} failed after 3 attempts: {error}"
                    ) from error
                print(f"TCP connect attempt {attempt}/3 failed: {error}. Retrying...")
                time.sleep(1)
        try:
            initial = read_snapshot(client, full_map=read_direct_frame(client))
        except (OSError, RuntimeError) as error:
            raise RuntimeError(f"Modbus initial read (unit 100) failed: {error}") from error
        required = READY_DAC | READY_INA1
        if initial["ready_mask"] & required != required:
            raise RuntimeError(
                "AO DAC or INA226 J1 unavailable; check J1 wiring and firmware profile"
            )
        if not status_healthy(initial["ina_status"]) or initial["ina_age_ms"] > 100:
            raise RuntimeError("INA226 J1 has no fresh calibrated measurement")
        stage = "requesting Direct PSoC lease"
        client.sock.settimeout(0.15)
        read_direct_frame(client)
        client.write_register(DIRECT_LEASE_HR, DIRECT_ARM)
        direct_armed = True
        require_live_frame(client)

        with (folder / "samples.csv").open("w", newline="", encoding="utf-8") as raw, (
            folder / "summary.csv"
        ).open("w", newline="", encoding="utf-8") as summary:
            samples = csv.DictWriter(raw, fieldnames=[
                "command_mA", "sample", "valid", *initial.keys(),
            ])
            stats = csv.writer(summary)
            samples.writeheader()
            stats.writerow([
                "command_mA", "valid_samples", "total_samples", "ina_mean_mA",
                "ina_sd_mA", "ai3_mean_mA", "ina_minus_ai3_mA",
                "ina_minus_command_mA", "ina_bus_mean_V",
            ])
            summary.flush()
            for target_ua in (4000, 12000, 20000):
                stage = "checking Direct PSoC lease before AO3 write"
                require_live_frame(client)
                write_attempted = True
                stage = f"writing AO3 {target_ua / 1000:g} mA (FC06 HR2)"
                client.write_register(2, target_ua)
                stage = "settling after AO3 write"
                deadline = time.monotonic() + 0.5
                while time.monotonic() < deadline:
                    require_live_frame(client)
                    time.sleep(0.05)
                valid = []
                for sample in range(1, 11):
                    stage = f"reading {target_ua / 1000:g} mA sample {sample}"
                    data = read_snapshot(client, full_map=require_live_frame(client))
                    healthy = snapshot_healthy(data, target_ua, 100, require_ai=not args.ina_only)
                    samples.writerow(dict(data, command_mA=target_ua / 1000,
                                          sample=sample, valid=int(healthy)))
                    raw.flush()
                    if healthy:
                        valid.append(data)
                    if data["command_ua"] != target_ua:
                        raise RuntimeError("AO3 command changed during sampling")
                    time.sleep(0.08)
                if not valid:
                    stats.writerow([target_ua / 1000, 0, 10, "", "", "", "", "", ""])
                    summary.flush()
                    raise RuntimeError(f"No valid samples at {target_ua / 1000:g} mA")
                if target_ua == SAFE_CURRENT_UA:
                    if args.ina_only:
                        baseline_ok = all(3000 <= row["ina_ua"] <= 5000 for row in valid)
                        baseline_name = "INA226 current"
                    else:
                        baseline_ok = all(
                            3000 <= row["ai_ua"] <= 5000 and 750 <= row["ina_bus_mv"] <= 1250
                            for row in valid
                        )
                        baseline_name = "250-ohm loop"
                    if len(valid) != 10 or not baseline_ok:
                        raise RuntimeError(f"4 mA baseline failed the {baseline_name} check; see samples.csv")
                ina = [row["ina_ua"] / 1000 for row in valid]
                ai = fmean(row["ai_ua"] for row in valid) / 1000
                avg = fmean(ina)
                bus = fmean(row["ina_bus_mv"] for row in valid) / 1000
                sd = f"{stdev(ina):.4f}" if len(ina) > 1 else ""
                stats.writerow([target_ua / 1000, len(valid), 10, f"{avg:.4f}", sd,
                                "" if args.ina_only else f"{ai:.4f}",
                                "" if args.ina_only else f"{avg - ai:+.4f}",
                                f"{avg - target_ua / 1000:+.4f}", f"{bus:.4f}"])
                summary.flush()
                ai_display = "" if args.ina_only else f", AI3 {ai:.3f} mA"
                print(f"{target_ua / 1000:g} mA: INA J1 {avg:.3f} mA"
                      f"{ai_display}, valid {len(valid)}/10")
                if len(valid) != 10:
                    result = 1
    except KeyboardInterrupt:
        result = 130
    except (OSError, RuntimeError) as error:
        print(f"Test stopped during {stage}: {error}")
        result = 2
    finally:
        if client is not None:
            try:
                if direct_armed:
                    try:
                        if write_attempted:
                            require_live_frame(client)
                            client.write_register(2, SAFE_CURRENT_UA)
                            if client.read_holding(2, 1) != [SAFE_CURRENT_UA]:
                                raise RuntimeError("AO3 command readback differs")
                            print("AO3 command restored to 4 mA")
                    finally:
                        client.write_register(DIRECT_LEASE_HR, DIRECT_DISARM)
            except (OSError, RuntimeError) as error:
                print(f"AO3 restore unconfirmed: {error}")
                result = 2
            finally:
                client.close()
    return result


if __name__ == "__main__":
    raise SystemExit(main())
