"""Core domain types for the scheduling solver.

Terminology follows the planning document (Hospital_Scheduling_Plan.docx v0.5):
- sections: Copii Mari (BIG) / Sugari (SMALL)
- shifts: Z (day), N (night), K (kitchen 8h), H (head-nurse 8h), T (top-up 4-8h),
  8 (infirmiere 8h day slot). Clock times differ by staff type - asistente work
  07-19/19-07, infirmiere 06-18/18-06 - see NIGHT_SPLIT.

Months no longer carry any hour debt: every month stands alone. Each nurse aims
for the schedule's base target, less a slice of its overtime for every Co day she
takes (see ScheduleInput.effective_target), so a nurse on leave does less overtime
than one who worked the whole month. The signed distance to that target
(owed = total - target) is still reported and, beyond Config.band, blocks
approval - but nothing rolls into the next month.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from enum import Enum

BIG = "BIG"      # Copii Mari
SMALL = "SMALL"  # Sugari
SECTION_LABEL = {BIG: "Copii Mari", SMALL: "Sugari"}

# Staff types scheduled completely separately (infirmiere plan 2026-07-14):
# asistente (nurses, everything historical) and infirmiere (nurse aides).
STAFF_NURSE = "asistenta"
STAFF_AIDE = "infirmiera"


class Shift(str, Enum):
    # Clock times below are the asistente ones; infirmiere run an hour earlier
    # (see NIGHT_SPLIT). Only the night's times reach the arithmetic.
    DAY = "Z"       # 12h: asistente 07:00-19:00, infirmiere 06:00-18:00
    NIGHT = "N"     # 12h across midnight: asistente 19:00-07:00 (5h/7h),
                    # infirmiere 18:00-06:00 (6h/6h)
    KITCHEN = "K"   # 8h kitchen slot, exactly one every day, kitchen-capable only
    HEAD = "H"      # 8h head-nurse shift, every working day, head nurse only
    TOPUP = "T"     # 4h or 8h gap-closing shift (infirmiere 4h = 06:00-10:00),
                    # max one per nurse per month
    EIGHT = "8"     # 8h daytime shift (infirmiere 06:00-14:00), every calendar day


FIXED_DURATION = {Shift.DAY: 12, Shift.NIGHT: 12, Shift.KITCHEN: 8,
                  Shift.HEAD: 8, Shift.EIGHT: 8}
TOPUP_DURATIONS = (4, 8)
# "8" is a request for the 8h day shift: the existing daily slot for infirmiere,
# and a request-only 8h shift for asistente (the solver never places it unasked).
REQUEST_KINDS = ("Z", "N", "K", "8", "FREE")

# Clock times differ by staff type (decided 2026-07-16):
#   asistente   Z 07:00-19:00, N 19:00-07:00
#   infirmiere  Z 06:00-18:00, N 18:00-06:00, 8h slot 06:00-14:00, 4h top-up 06:00-10:00
# Only the night needs modelling. It is the one shift that crosses midnight, so
# its 12h fall in two different calendar days, and which side they land on picks
# their normal/weekend bucket. Every other shift sits inside a single day, so
# only its duration matters and its clock times never reach the arithmetic.
NIGHT_SPLIT = {
    STAFF_NURSE: (5, 7),   # 19:00-24:00 = 5h that day, 00:00-07:00 = 7h the next
    STAFF_AIDE: (6, 6),    # 18:00-24:00 = 6h that day, 00:00-06:00 = 6h the next
}
NIGHT_ENDS_AT = {STAFF_NURSE: "07:00", STAFF_AIDE: "06:00"}


@dataclass(frozen=True)
class ShiftRequest:
    """A nurse's wish for a specific day, entered by the manager together with
    the Co days before generation. Decided: soft by default (denied ones are
    reported), hard via the must-have flag; kinds Z / N / K / FREE; no monthly
    limit; the one-per-section rule and hour targets outrank requests."""
    nurse_id: int
    date: dt.date
    kind: str            # one of REQUEST_KINDS
    hard: bool = False


@dataclass(frozen=True)
class Nurse:
    id: int
    name: str
    section: str                  # BIG | SMALL
    role: str = "nurse"           # nurse | manager_nurse
    kitchen_capable: bool = False

    @property
    def is_head(self) -> bool:
        return self.role == "manager_nurse"


@dataclass
class Config:
    extra_day_cap: int = 2        # day-shift staffing allowed above the minimum of 2
    extra_night_cap: int = 2
    band: int = 12                # max |target deviation| the solver may leave per nurse
    min_nights: int = 3           # per non-head nurse, relaxed only when leave makes it impossible
    # Every rostered non-head nurse must reach this many 100% (weekend/holiday)
    # hours - hard (decided 2026-09-16). The head works only 8h weekday shifts and
    # is exempt; prechecks reject a roster whose available weekends cannot supply it.
    weekend_floor: int = 24
    # Infirmiere only: hard ceiling on consecutive working days (decided
    # 2026-09-17), so an aide runs short 8-Z-N stretches (3 days), never 8-8-Z-N.
    # Since 2026-11-18 the 8-Z-N block itself is a hard rule (see model.py); this
    # cap still keeps a top-up from being glued onto a block.
    max_consec_aide: int = 3
    seed: int = 42
    max_time_s: float = 30.0
    # Optional CP-SAT deterministic-time budget. Unlike max_time_s it does not
    # depend on CPU load, so with workers=1 the same seed gives the same schedule
    # even when the search stops before proving optimality (used by tests).
    max_det_time: float | None = None
    workers: int = 8
    # objective weights, roughly an order of magnitude apart (priority list)
    # Per hour of |target deviation|, both staff types. Everyone must land EXACTLY
    # on her monthly target (infirmiere decided 2026-11-19, asistente and their
    # head 2026-12-15), so a missed hour costs as much as the hard floors (W_HARD
    # in model.py) and outranks every soft term - weekend/8h fairness, top-ups,
    # the 1+1 night split, requests, and the infirmiere 2Z+1N swap and block
    # breaks, which are accepted when they are what makes the hours exact. When a
    # month is too tight for exact hours the solver gets as close as it can and
    # the gap stays a warning (approval still allowed), as decided.
    w_dev: int = 100_000
    w_request: int = 500          # per denied request (below targets, above top-ups)
    w_topup: int = 300            # per top-up used
    # The 100%-bonus (weekend/holiday) hours are shared in proportion to how much
    # of the month each nurse is actually available, so a nurse on Co carries a
    # little fewer than a colleague who worked the whole month - graded, not
    # equalised and not collapsed to the floor (decided 2026-09-17, replacing the
    # old equalise + leave-push that was bang-bang: all-equal or floor-vs-rest).
    # With nobody on leave every share is equal - the old "spread evenly". The
    # penalty is on a presence-scaled deviation (~100x hours), so this small
    # weight already reads as ~100/hour of deviation: above the minor spreads,
    # but kept below w_dev so weekend fairness never buys a missed hour target.
    w_weekend_fair: int = 1
    # Infirmiere only: balances the daily 8h slot across aides the same way -
    # each aide's 8h-shift count is pulled toward a share proportional to how much
    # of the month she is available, so one aide does not collect 10 eights while
    # another gets 1 (decided 2026-09-17). Small and below w_dev, so the hour
    # target (which naturally keeps heavy-Co aides on 12h shifts) still wins.
    w_eight_fair: int = 1
    w_nspread: int = 30           # night-count spread across nurses
    w_kitchen_run: int = 20       # >3 consecutive kitchen days
    w_cluster: int = 20           # >5 working days in any 7-day window
    w_kspread: int = 10           # kitchen-count spread among kitchen-capable
    # Infirmiere only: cost per day where the daily 8h slot is swapped for a
    # second Z (1Z+1N+1x8 -> 2Z+1N). Far below an hour of deviation (w_dev), so a
    # swap is taken whenever it makes the hours exact or leave leaves no other
    # way to cover the day, and avoided otherwise.
    w_eight_swap: int = 2000
    # Infirmiere only: work comes in 8 -> Z -> N blocks on three consecutive days,
    # followed by 48h off (decided 2026-11-18). A Z that is not preceded by the
    # block's 8h shift - the second Z of a 2Z+1N swap day, or the Z the day after a
    # swap day - is the one tolerated break of the block, allowed only around a
    # swap day and penalised per occurrence. Well above the minor soft terms, but
    # below an hour of target deviation (w_dev): exact hours come first
    # (decided 2026-11-19), so a block is broken when coverage, leave or the exact
    # hour target forces it - never for fairness.
    w_aide_block_break: int = 20_000
    # Asistente only: cost per day+section where a section has no night nurse (the
    # 2+0 / 0+2 split). Nights are exactly 2/day and 1+1 across the two sections is
    # the norm; this makes the solver keep 1+1 unless the imbalance is needed to
    # hit hour targets or cover leave. DELIBERATELY far below w_dev (per hour): an
    # hour target must never be missed just to preserve 1+1, so a 2+0 day is taken
    # whenever it strictly helps the hours, and 1+1 wins only when target-neutral.
    # No 4th-day penalty: with nights fixed at 2, everyone reaching the monthly
    # target forces a 4th day shift on ~2/3 of days, so a penalty could not reduce
    # it (measured) and only muddied the objective, leaving the solver stuck on
    # costlier feasible solutions. The day cap stays a hard 4; the day shift simply
    # carries the surplus the nights no longer do.
    w_night_section: int = 600
    # Asistente head nurse (decided 2026-12-15: she too lands exactly on the
    # month's target). Her default is the 8h H on every working day, which only
    # ever gives the norm (working_days x 8). The difference to the target is made
    # up, cheapest first, by a 12h Z instead of the H on a working day (+4h; the
    # next day must then be free, so in practice the day before a weekend or a
    # holiday), a 12h Z on a weekend/holiday (+12h), and, only when the target is
    # below the norm or rest forces it, a working day without her (-8h, the
    # head_missing warning). All far below an hour of deviation (w_dev).
    w_head_long: int = 50          # per working day on Z instead of H
    w_head_weekend: int = 200      # per weekend/holiday Z
    w_head_off: int = 1_000        # per working day without her (not Co)


@dataclass
class ScheduleInput:
    year: int
    month: int
    base_target: int
    nurses: list[Nurse]
    staff_type: str = STAFF_NURSE   # STAFF_NURSE | STAFF_AIDE (separate lifecycles)
    leave: dict[int, set[dt.date]] = field(default_factory=dict)          # Co dates per nurse id
    prev_tail: dict[int, dict[dt.date, Shift]] = field(default_factory=dict)  # last 2 days of prev month
    requests: list[ShiftRequest] = field(default_factory=list)
    holidays: set[dt.date] | None = None    # None -> Romanian public holidays computed automatically
    config: Config = field(default_factory=Config)
    locks: list[Assignment] = field(default_factory=list)  # cells pinned before solving (M3 editor)

    def effective_target(self, nurse_id: int) -> int:
        """The hour target this nurse aims for.

        Asistente: exactly base_target - the number the manager picks when
        creating the schedule - for every nurse, the head included and Co or not
        (decided 2026-12-15: each asistenta's total, worked hours plus the 8h
        credit per Co day, must equal that number exactly).

        Infirmiere: an aide with Co (concediu) does less overtime than a colleague
        who works the whole month (decided 2026-09-15): the overtime portion - the
        part of base_target above the month's working-days norm (working_days x 8)
        - is scaled down in proportion to her Co days, so every Co day sheds a
        slice of it and a full month of Co removes it entirely. An aide with no Co
        keeps the full base_target. When base_target is at or below the norm there
        is no overtime to scale and everyone keeps base_target. Months carry no
        hour debt - each stands alone, nothing rolls into the next.
        """
        from . import calendar as cal  # local: calendar imports domain
        if self.staff_type != STAFF_AIDE:
            return self.base_target
        co_days = len(self.leave_of(nurse_id))
        if co_days == 0:
            return self.base_target
        holidays = self.holidays if self.holidays is not None \
            else cal.default_holidays(self.year, self.month)
        wd = cal.working_days(self.year, self.month, holidays)
        overtime = self.base_target - wd * 8
        if overtime <= 0:
            return self.base_target
        return self.base_target - round(overtime * co_days / wd)

    def leave_of(self, nurse_id: int) -> set[dt.date]:
        return self.leave.get(nurse_id, set())

    def blocked_of(self, nurse_id: int, holidays: set[dt.date]) -> set[dt.date]:
        """Off days bracketed by this nurse's own Co on both sides (see
        calendar.bridged_offdays): she is away across them, so they are
        unworkable. Unlike leave_of they earn no credit and are derived, never
        stored - days_off stays the single source of truth."""
        from . import calendar as cal  # local: calendar imports domain
        return cal.bridged_offdays(self.year, self.month, holidays, self.leave_of(nurse_id))

    def unavailable_of(self, nurse_id: int, holidays: set[dt.date]) -> set[dt.date]:
        """Every day the nurse cannot be given a shift: her leave plus the off
        days her leave bridges."""
        return self.leave_of(nurse_id) | self.blocked_of(nurse_id, holidays)

    def night_blocked_of(self, nurse_id: int) -> set[dt.date]:
        """Days this nurse may not work a NIGHT: the day before each Co day.

        A night crosses midnight (asistente 19:00-07:00, infirmiere 18:00-06:00),
        so it spends its last hours on the following day - see NIGHT_SPLIT. A
        night the day before a Co day would have her working her own leave day.
        Only the night is forbidden: a Z, K, 8 or top-up on that day ends before
        midnight and is fine.

        Within the month only (decided): a Co on the 1st says nothing about the
        previous month's last day, which is usually locked and uncorrectable.
        """
        first = dt.date(self.year, self.month, 1)
        eve = {d - dt.timedelta(days=1) for d in self.leave_of(nurse_id)}
        return {d for d in eve if d >= first}


@dataclass(frozen=True)
class Assignment:
    nurse_id: int
    date: dt.date
    shift: Shift
    duration: int
    normal_hours: int
    weekend_hours: int


@dataclass
class Issue:
    level: str      # "error" | "violation" | "warning" | "info"
    code: str
    message: str
    nurse_id: int | None = None
    date: dt.date | None = None
