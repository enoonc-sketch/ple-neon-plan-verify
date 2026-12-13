"""T02 Domain Solver: Parameterized Solar Witness Test Scope & Schedule Builder."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any


def parse_hhmm(hhmm: str) -> int:
    """Convert HH:MM string to minutes since midnight."""
    h, m = hhmm.strip().split(":")
    return int(h) * 60 + int(m)


def fmt_hhmm(minutes: int) -> str:
    """Format minutes since midnight as HH:MM."""
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def subtract_business_days(anchor: date, business_days: int, holidays: set[date]) -> date:
    """Back-calculate exact calendar date by subtracting business days (skipping weekends & holidays)."""
    if business_days < 0:
        raise ValueError("business_days must be non-negative")
    curr = anchor
    remaining = business_days
    while remaining > 0:
        curr -= timedelta(days=1)
        if curr.weekday() < 5 and curr not in holidays:
            remaining -= 1
    return curr


def next_business_day(anchor: date, holidays: set[date]) -> date:
    """Return the next business day after anchor, skipping weekends and holidays."""
    curr = anchor + timedelta(days=1)
    while curr.weekday() >= 5 or curr in holidays:
        curr += timedelta(days=1)
    return curr


@dataclass
class WitnessScopeItem:
    """Seven-element witness test procedure entry."""

    test_id: str
    test_object: str
    standard_ref: str
    prerequisites: str
    procedure_steps: list[str]
    pass_fail_criteria: str
    field_record_fields: list[str]
    requires_high_irradiance: bool = False
    requires_reconnect_delay: bool = False
    requires_outage_window: bool = False
    resource_team: str = "Protection_Test_Team"


@dataclass
class ScheduleSlot:
    """Single time-bounded execution slot in the witness day schedule."""

    slot_id: str
    test_id: str
    title: str
    start: str
    end: str
    duration_min: int
    owner: str
    resource_team: str
    irradiance_dep: bool
    outage_dep: bool
    includes_reconnect_delay_s: int = 0
    includes_ramp_s: int = 0
    notes: str = ""


@dataclass
class T02WitnessPackage:
    """Complete structured output package for T02."""

    site_name: str
    witness_date: str
    rain_date: str
    pre_milestones: list[dict[str, Any]] = field(default_factory=list)
    pre_commissioning_prerequisites: list[str] = field(default_factory=list)
    instrument_calibration_register: list[dict[str, Any]] = field(default_factory=list)
    scope_items: list[WitnessScopeItem] = field(default_factory=list)
    schedule_slots: list[ScheduleSlot] = field(default_factory=list)
    raci_matrix: list[dict[str, str]] = field(default_factory=list)
    safety_protocol: dict[str, Any] = field(default_factory=dict)
    weather_contingency: dict[str, Any] = field(default_factory=dict)
    sign_off_sheet: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Serialize the package to a JSON-compatible dictionary."""
        return {
            "site_name": self.site_name,
            "witness_date": self.witness_date,
            "rain_date": self.rain_date,
            "pre_milestones": self.pre_milestones,
            "pre_commissioning_prerequisites": self.pre_commissioning_prerequisites,
            "instrument_calibration_register": self.instrument_calibration_register,
            "scope_items": [vars(s) for s in self.scope_items],
            "schedule_slots": [vars(s) for s in self.schedule_slots],
            "raci_matrix": self.raci_matrix,
            "safety_protocol": self.safety_protocol,
            "weather_contingency": self.weather_contingency,
            "sign_off_sheet": self.sign_off_sheet,
        }


def build_witness_package(
    inputs: dict[str, Any],
    witness_date_iso: str,
    holidays_iso: list[str],
    solar_window: tuple[str, str] = ("10:00", "14:30"),
    ramp_time_s: int = 120,
) -> T02WitnessPackage:
    """Deterministically build the T02 witness test package from parsed inputs_t02.json."""
    site = inputs["site"]
    system = inputs["system"]
    settings = inputs.get("protection_settings", [])
    reconnect_s = int(inputs.get("reconnect_delay_s", 300))
    lead = inputs.get(
        "pre_witness_lead_days",
        {"submit_plan": 15, "utility_notice": 10, "submit_precomm_report": 5},
    )

    w_date = date.fromisoformat(witness_date_iso)
    holidays = {date.fromisoformat(h) for h in holidays_iso}
    rain_date = next_business_day(w_date, holidays)

    milestones = [
        {
            "milestone_id": "MS-01",
            "name": "Submit Witness Test Plan & Protection Settings Package",
            "lead_business_days": int(lead["submit_plan"]),
            "due_date": subtract_business_days(w_date, int(lead["submit_plan"]), holidays).isoformat(),
            "owner": "EPC Lead / PE",
        },
        {
            "milestone_id": "MS-02",
            "name": "Utility Witness Reservation & Municipal Outage/Access Notice",
            "lead_business_days": int(lead["utility_notice"]),
            "due_date": subtract_business_days(w_date, int(lead["utility_notice"]), holidays).isoformat(),
            "owner": "EPC Lead / Municipal Owner",
        },
        {
            "milestone_id": "MS-03",
            "name": (
                "Hard Gate: Submit Signed NETA ATS Pre-Commissioning Report, "
                "NIST Calibration Certs & OEM Passwords"
            ),
            "lead_business_days": int(lead["submit_precomm_report"]),
            "due_date": subtract_business_days(w_date, int(lead["submit_precomm_report"]), holidays).isoformat(),
            "owner": "Protection Test Engineer / EPC Lead",
        },
        {
            "milestone_id": "MS-04",
            "name": "24-Hour Weather & Irradiance Forecast Go/No-Go Review",
            "lead_business_days": 1,
            "due_date": subtract_business_days(w_date, 1, holidays).isoformat(),
            "owner": "Utility Witness / EPC Lead",
        },
    ]

    precomm_list = [
        (
            "DC string open-circuit voltage (Voc), polarity, and 1000 V DC Megger "
            "insulation resistance test report (NETA ATS 7.3/7.9)"
        ),
        "AC feeder continuity, torque verification, and breaker contact resistance / DLRO report (NETA ATS 7.6)",
        (
            "Inverter cold commissioning, firmware version screenshots, "
            "UL 1741 SA/SB grid profile lock & OEM access credentials"
        ),
        "Relay bench secondary injection pre-test report & trip coil continuity verification (NETA ATS 7.9)",
        "Valid NIST-traceable calibration certificates for all test instruments (expiry > witness_date)",
    ]

    inv_ids = [inv["id"] for inv in system.get("inverters", [])]
    inv_summary = ", ".join(inv_ids) if inv_ids else "All Site Inverters"
    ansi_summary = ", ".join(
        (
            f"{p['ansi_code']}({p['function']}: {p['pickup_pu']} pu / "
            f"{p['clearing_time_s']} s ±{p['tol_v_pct']}% / ±{p['tol_t_s']} s)"
        )
        for p in settings
    )

    scope: list[WitnessScopeItem] = [
        WitnessScopeItem(
            test_id="WT-01",
            test_object="Site Safety Tailboard, PPE/LOTO Verification & Pre-Commissioning Gate Audit",
            standard_ref="NFPA 70E Art. 120/130; OSHA 1910.269; NETA ATS",
            prerequisites="All MS-01..MS-04 submittals approved; valid NIST calibration certs on site.",
            procedure_steps=[
                "Conduct joint tailboard briefing covering Arc Flash Boundary, shock boundaries, and muster point.",
                "Verify PPE ratings, LOTO lockbox readiness, and municipal site access/outage clearance.",
                "Audit signed NETA ATS pre-commissioning package and NIST calibration expiry dates.",
            ],
            pass_fail_criteria=(
                "100% personnel signed tailboard; PPE >= Arc Flash label cal/cm^2; "
                "all NIST cert expiry dates > witness_date; zero open safety holds."
            ),
            field_record_fields=[
                "Briefing_Time",
                "Attendee_Count",
                "PPE_Level_Verified",
                "NIST_Certs_Verified",
                "Result",
            ],
            resource_team="All_Parties",
        ),
        WitnessScopeItem(
            test_id="WT-02",
            test_object=f"Visual, Nameplate, AC Disconnect & Grid Profile Verification ({inv_summary})",
            standard_ref="NEC 690.13, 690.56, 705.20; UL 1741 SA/SB",
            prerequisites="WT-01 passed; inverters powered for HMI/communication readout.",
            procedure_steps=[
                "Inspect lockable, visible-break AC Disconnect location, labeling, and permanent one-line placard.",
                f"Verify model, serial number, firmware, and password-locked Grid Profile ({inv_summary}).",
                "Confirm grounding/bonding continuity tags and PCC breaker nameplate ratings match approved SLD.",
            ],
            pass_fail_criteria=(
                "100% match between field nameplates/firmware/Grid Profile and approved settings sheet; "
                "AC disconnect lockable in OPEN position; permanent NEC 690.56 signage installed."
            ),
            field_record_fields=[
                "AC_Disc_ID",
                "Inverter_Firmware_Match",
                "Grid_Profile_Locked",
                "Signage_Verified",
                "Result",
            ],
            resource_team="Protection_Test_Team",
        ),
    ]

    if system.get("has_relay", False):
        scope.append(
            WitnessScopeItem(
                test_id="WT-03",
                test_object=f"Dedicated Protection Relay Secondary Injection & Trip Circuit ({ansi_summary})",
                standard_ref="IEEE 1547-2018 Sec. 6; IEEE 1547.1-2020; NETA ATS Sec. 7.9",
                prerequisites="WT-02 passed; municipal outage window active; test switches isolated with LOTO.",
                procedure_steps=[
                    "Connect calibrated secondary injection test set to relay test switches.",
                    "Inject voltage/frequency ramps for every approved ANSI element and measure pickup/clearing time.",
                    "Verify physical trip of PCC main breaker via relay trip output and confirm breaker open status.",
                ],
                pass_fail_criteria=(
                    "Every ANSI element satisfies |(X_meas - X_set)/X_set| <= tol_v_pct and "
                    "t_trip_meas <= clearing_time_s + tol_t_s; PCC breaker physically trips on command."
                ),
                field_record_fields=[
                    "ANSI_Code",
                    "Pickup_Meas",
                    "Trip_Time_s",
                    "Breaker_Trip_Confirmed",
                    "Result",
                ],
                requires_outage_window=True,
                resource_team="Protection_Test_Team",
            )
        )

    scope.extend(
        [
            WitnessScopeItem(
                test_id="WT-04",
                test_object=f"Unintentional Islanding / Loss of Utility Disconnection ({inv_summary})",
                standard_ref="IEEE 1547-2018 Sec. 8.1; IEEE 1547.1-2020 Sec. 11",
                prerequisites=(
                    f"WT-02/WT-03 passed; POA irradiance >= {site['min_irradiance_wm2']} W/m^2 "
                    "and P_actual >= 20% P_ac."
                ),
                procedure_steps=[
                    "Confirm all inverters exporting steady power >= 20% rated kWac and record baseline kW/V/I.",
                    "Open upstream PCC utility disconnect switch while recording multi-channel PQ waveforms.",
                    "Measure time from switch open to zero current/voltage decay on inverter side of PCC.",
                ],
                pass_fail_criteria=(
                    "All inverters cease to energize PCC within <= 2.0 s; "
                    "residual bus voltage decays to <= 5% nominal; zero backfeed."
                ),
                field_record_fields=["Irradiance_Wm2", "PreTrip_kWac", "Clearing_Time_s", "Residual_V", "Result"],
                requires_high_irradiance=True,
                requires_reconnect_delay=True,
                resource_team="Protection_Test_Team",
            ),
            WitnessScopeItem(
                test_id="WT-05",
                test_object=f"Utility Restoration, {reconnect_s} s Reconnect Delay & Soft-Start Ramp ({inv_summary})",
                standard_ref="IEEE 1547-2018 Sec. 4.10; IEEE 1547.1-2020",
                prerequisites="WT-04 completed with inverters in tripped/standby state; irradiance >= threshold.",
                procedure_steps=[
                    "Reclose upstream PCC switch and start calibrated stopwatch upon stable nominal V/Hz.",
                    f"Observe inverters remain at 0.0 kW output for full continuous {reconnect_s} s stability timer.",
                    "Record reconnection timestamp and verify smooth active power soft-start ramp to steady output.",
                ],
                pass_fail_criteria=(
                    f"Measured wait time >= {reconnect_s} s (0 s premature close); "
                    "smooth monotonic soft-start ramp within approved rate."
                ),
                field_record_fields=[
                    "PCC_Close_Time",
                    "First_Export_Time",
                    "Measured_Delay_s",
                    "Ramp_Duration_s",
                    "Result",
                ],
                requires_high_irradiance=True,
                requires_reconnect_delay=True,
                resource_team="Protection_Test_Team",
            ),
            WitnessScopeItem(
                test_id="WT-06",
                test_object=(
                    "NEC 690.12 Rapid Shutdown & E-Stop"
                    + (" + DTT Intertrip Verification" if system.get("has_dtt", False) else " Verification")
                ),
                standard_ref="NEC (NFPA 70) Art. 690.12; IEEE 1547-2018",
                prerequisites=(
                    "Inverters energized and exporting; calibrated True-RMS DC voltmeter staged "
                    "at array boundary and inside array."
                ),
                procedure_steps=[
                    "Initiate Rapid Shutdown / E-Stop pushbutton (and DTT signal if equipped) and start stopwatch.",
                    "Measure DC conductor voltage outside array boundary (1 ft) and inside array at t <= 30 s.",
                    f"Reset E-Stop, verify mandatory {reconnect_s} s reconnect delay prior to re-export.",
                ],
                pass_fail_criteria=(
                    "Within <= 30.0 s: outside-boundary DC <= 30.0 V AND inside-boundary DC <= 80.0 V; "
                    f"AC output = 0 A; post-reset delay >= {reconnect_s} s."
                ),
                field_record_fields=[
                    "V_dc_Outside_30s",
                    "V_dc_Inside_30s",
                    "Decay_Time_s",
                    "PostReset_Delay_s",
                    "Result",
                ],
                requires_high_irradiance=True,
                requires_reconnect_delay=True,
                resource_team="Protection_Test_Team",
            ),
        ]
    )

    if system.get("has_scada", False):
        scope.append(
            WitnessScopeItem(
                test_id="WT-07",
                test_object="SCADA / RTU Telemetry, Status Points & Remote Active/Reactive Curtailment Loop",
                standard_ref="IEEE 1547-2018 Sec. 10 (Interoperability); IA Telemetry Exhibit",
                prerequisites="Inverters online in high-irradiance window; utility dispatch desk on bridge.",
                procedure_steps=[
                    "Verify live SCADA readout of kW, kVAR, V_L-L, Hz, and breaker status against local PQ meter.",
                    "Issue remote curtailment setpoint (e.g., 50% P_ac) from utility dispatch and log response time.",
                    "Release curtailment and confirm return to available solar output.",
                ],
                pass_fail_criteria=(
                    "Analog telemetry error <= +/-2.0% of meter reading; status points 100% accurate; "
                    "curtailment settles within +/-2% of setpoint in <= 30 s."
                ),
                field_record_fields=["Meter_kW", "SCADA_kW", "Error_Pct", "Curtail_Settling_s", "Result"],
                requires_high_irradiance=True,
                resource_team="Protection_Test_Team",
            )
        )

    scope.append(
        WitnessScopeItem(
            test_id="WT-08",
            test_object="Steady-State Export, 3-Phase Balance, Volt-VAR / PF & Bidirectional Revenue Meter Check",
            standard_ref="IEEE 1547-2018 Sec. 5; ANSI C84.1",
            prerequisites="All protection/trip tests complete; inverters operating at steady export in solar window.",
            procedure_steps=[
                "Record 15-minute steady-state 3-phase voltages, currents, power factor, and THD at PCC.",
                "Verify voltage/current phase unbalance and confirm bidirectional utility meter registers export.",
                "Conduct final restoration walkdown, remove test leads, close punchlist, and execute 4-party sign-off.",
            ],
            pass_fail_criteria=(
                "3-phase voltage/current unbalance < 2.0%; PF within +/-0.01 of approved setpoint; "
                "revenue meter increments export register; all 4 parties sign."
            ),
            field_record_fields=[
                "V_Unbalance_Pct",
                "I_Unbalance_Pct",
                "Measured_PF",
                "Export_kWh_Delta",
                "Final_Verdict",
            ],
            requires_high_irradiance=True,
            resource_team="All_Parties",
        )
    )

    work_start = parse_hhmm(site["work_window"][0])
    work_end = parse_hhmm(site["work_window"][1])
    outage_start = parse_hhmm(site.get("outage_window", ["08:00", "10:00"])[0])
    solar_start = parse_hhmm(solar_window[0])

    dead_time_min = (reconnect_s + ramp_time_s + 59) // 60
    slots: list[ScheduleSlot] = []
    cursor = work_start
    seq = 1

    def add_slot(
        test_id: str,
        title: str,
        dur_min: int,
        owner: str,
        team: str,
        irr: bool = False,
        outage: bool = False,
        rec_s: int = 0,
        rmp_s: int = 0,
        notes: str = "",
    ) -> None:
        nonlocal cursor, seq
        slots.append(
            ScheduleSlot(
                slot_id=f"S-{seq:02d}",
                test_id=test_id,
                title=title,
                start=fmt_hhmm(cursor),
                end=fmt_hhmm(cursor + dur_min),
                duration_min=dur_min,
                owner=owner,
                resource_team=team,
                irradiance_dep=irr,
                outage_dep=outage,
                includes_reconnect_delay_s=rec_s,
                includes_ramp_s=rmp_s,
                notes=notes,
            )
        )
        cursor += dur_min
        seq += 1

    add_slot(
        "WT-01",
        "Safety Tailboard, PPE/LOTO & Pre-Comm Gate Audit",
        30,
        "EPC Lead / Utility Witness",
        "All_Parties",
    )
    if cursor < outage_start:
        add_slot("TRANSITION", "Site Mobilization to PCC Switchgear", outage_start - cursor, "EPC Lead", "All_Parties")
    add_slot(
        "WT-02",
        "Visual, Nameplate, AC Disconnect & Grid Profile Audit",
        30,
        "Protection Test Engineer",
        "Protection_Test_Team",
    )
    if system.get("has_relay", False):
        add_slot(
            "WT-03",
            "Relay Secondary Injection & PCC Breaker Trip Test",
            75,
            "Protection Test Engineer",
            "Protection_Test_Team",
            outage=True,
            notes="Executed inside approved municipal outage window; zero irradiance dependency.",
        )

    if cursor < solar_start:
        add_slot(
            "TRANSITION",
            "Restore Municipal Main, Remove Relay Test Leads & Wait for High-Irradiance Window",
            solar_start - cursor,
            "EPC Lead / Protection Test Engineer",
            "Protection_Test_Team",
        )

    add_slot(
        "WT-04",
        "Loss of Utility / Anti-Islanding Disconnection Test (Full-Site PCC Open)",
        max(25, dead_time_min + 18),
        "Utility Witness / Protection Test Engineer",
        "Protection_Test_Team",
        irr=True,
        rec_s=reconnect_s,
        rmp_s=ramp_time_s,
        notes=f"Includes setup, PCC open, <=2.0s trip capture, and full {reconnect_s}s+{ramp_time_s}s recovery margin.",
    )
    add_slot(
        "WT-05",
        f"Utility Restoration, {reconnect_s} s Reconnect Delay & Soft-Start Ramp",
        max(20, dead_time_min + 13),
        "Utility Witness / Protection Test Engineer",
        "Protection_Test_Team",
        irr=True,
        rec_s=reconnect_s,
        rmp_s=ramp_time_s,
        notes=(
            f"Explicitly accounts for {reconnect_s}s IEEE 1547 stability timer + "
            f"{ramp_time_s}s soft-start ramp + logging."
        ),
    )
    add_slot(
        "WT-06",
        "NEC 690.12 Rapid Shutdown (30s Voltage Decay) & E-Stop/Post-Reset Delay",
        max(30, dead_time_min + 23),
        "Protection Test Engineer / AHJ Inspector",
        "Protection_Test_Team",
        irr=True,
        rec_s=reconnect_s,
        rmp_s=ramp_time_s,
        notes=f"Measures <=30V outside / <=80V inside within 30s, plus {reconnect_s}s post-reset reconnect wait.",
    )
    add_slot("BUFFER", "Mid-Test Contingency & Cloud-Transient Buffer", 15, "EPC Lead", "All_Parties")
    if system.get("has_scada", False):
        add_slot(
            "WT-07",
            "SCADA / RTU Telemetry & Remote Curtailment Closed-Loop Test",
            35,
            "Utility Witness / Inverter OEM",
            "Protection_Test_Team",
            irr=True,
        )
    add_slot(
        "WT-08",
        "Steady-State 3-Phase Balance, PF/Volt-VAR, Revenue Meter & Sign-Off",
        45,
        "Utility Witness / Municipal Owner / PE",
        "All_Parties",
        irr=True,
    )
    if cursor + 30 <= work_end:
        add_slot("BUFFER", "Closeout Contingency / Retest Margin", 30, "EPC Lead", "All_Parties")

    return T02WitnessPackage(
        site_name=site["name"],
        witness_date=w_date.isoformat(),
        rain_date=rain_date.isoformat(),
        pre_milestones=milestones,
        pre_commissioning_prerequisites=precomm_list,
        instrument_calibration_register=inputs.get("instruments", []),
        scope_items=scope,
        schedule_slots=slots,
        raci_matrix=[
            {
                "activity": "Witness Test Plan & Schedule",
                "Utility": "A/C", "Municipal": "C/I", "EPC": "R",
                "Protection_Eng": "C", "OEM": "I", "AHJ": "I",
            },
            {
                "activity": "Safety Tailboard & LOTO",
                "Utility": "C", "Municipal": "A", "EPC": "R",
                "Protection_Eng": "R", "OEM": "I", "AHJ": "I",
            },
            {
                "activity": "Secondary Injection (WT-03)",
                "Utility": "A", "Municipal": "I", "EPC": "C",
                "Protection_Eng": "R", "OEM": "I", "AHJ": "I",
            },
            {
                "activity": "Anti-Islanding & 300s Delay (WT-04/05)",
                "Utility": "A", "Municipal": "I", "EPC": "C",
                "Protection_Eng": "R", "OEM": "C", "AHJ": "I",
            },
            {
                "activity": "Rapid Shutdown (WT-06)",
                "Utility": "C", "Municipal": "I", "EPC": "R",
                "Protection_Eng": "R", "OEM": "C", "AHJ": "A",
            },
            {
                "activity": "SCADA & Steady-State Sign-Off (WT-07/08)",
                "Utility": "A", "Municipal": "A", "EPC": "R",
                "Protection_Eng": "C", "OEM": "R", "AHJ": "I",
            },
        ],
        safety_protocol={
            "loto_required": True,
            "nfpa_70e_ppe": "Arc-rated PPE >= panel Arc Flash label (min Cat 2 / 8 cal/cm^2) + insulated gloves",
            "tailboard_briefing_mandatory": True,
            "abort_criteria": [
                "Any LOTO breach, missing PPE, or unauthorized entry into Arc Flash Boundary",
                "Failure of PCC breaker or inverter to trip within IEEE 1547 clearing time (<= 2.0 s anti-islanding)",
                "Premature reconnection prior to full 300 s continuous stability timer",
                f"Sustained POA irradiance < {site['min_irradiance_wm2']} W/m^2 or P_actual < 20% P_ac in solar window",
            ],
        },
        weather_contingency={
            "min_irradiance_wm2": site["min_irradiance_wm2"],
            "min_power_ratio": 0.20,
            "forecast_check_hours_before": 24,
            "partial_execution_rule": (
                "If overcast on witness day, execute WT-01..WT-03 (static & secondary injection), "
                "sign off partial pass, and defer WT-04..WT-08 to Rain Date."
            ),
            "backup_rain_date": rain_date.isoformat(),
        },
        sign_off_sheet={
            "verdict_options": ["PASS", "CONDITIONAL_PASS", "FAIL_ABORT"],
            "signatories": [
                "Utility Witness Representative",
                "Municipal Facility Owner Representative",
                "EPC Commissioning Lead",
                "Licensed Professional Electrical Engineer (PE)",
            ],
        },
    )
