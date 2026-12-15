# Copyright (c) 2024, ALYF GmbH and contributors
# For license information, please see license.txt

import datetime
import math

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import (
	add_days,
	add_months,
	add_to_date,
	flt,
	get_last_day,
	get_link_to_form,
	get_quarter_ending,
	get_year_ending,
	getdate,
)

# The options of Weekday Working Time, in the order of `datetime.date.weekday()`
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


class EmploymentContract(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		from erpnext_germany.erpnext_germany.doctype.weekday_working_time.weekday_working_time import (
			WeekdayWorkingTime,
		)
		from erpnext_germany.erpnext_germany.doctype.work_remuneration.work_remuneration import (
			WorkRemuneration,
		)

		address: DF.SmallText | None
		amended_from: DF.Link | None
		birthday: DF.Date | None
		birthplace: DF.Data | None
		burlg_for_all_vacation_days: DF.Check
		company: DF.Link | None
		contract_type: DF.Literal["Contract", "Revision"]
		currency: DF.Link | None
		date_of_signature: DF.Date | None
		designation: DF.Link | None
		employee: DF.Link
		employee_name: DF.Data | None
		end_date: DF.Date | None
		first_name: DF.Data | None
		holiday_list: DF.Link | None
		job_description: DF.SmallText | None
		last_name: DF.Data | None
		notice_period: DF.Int
		notice_period_to: DF.Literal[
			"Any Day", "15th or End of Month", "End of Month", "End of Quarter", "End of Year"
		]
		notice_period_unit: DF.Literal["", "Days", "Weeks", "Months"]
		probation_months: DF.Int
		remuneration: DF.Table[WorkRemuneration]
		revision: DF.Int
		salutation: DF.Link | None
		start_date: DF.Date
		status: DF.Literal["Planned", "Active", "Ended", "Superseded"]
		vacation_days_per_year: DF.Float
		working_time_per_week: DF.Duration | None
		working_time_per_weekday: DF.Table[WeekdayWorkingTime]
	# end: auto-generated types

	def validate(self):
		self.validate_dates()
		self.validate_notice_period()
		self.validate_unique_weekdays()
		self.set_revision()
		self.warn_about_duplicate_revision()
		end_date = getdate(self.end_date) if self.end_date else None
		self.status = get_status(getdate(self.start_date), end_date, None, getdate())

	def before_submit(self):
		self.validate_unique_start_date()

	def before_update_after_submit(self):
		self.validate_dates()

	def on_submit(self):
		self.create_holiday_list_assignment()
		update_employee_contracts(self.employee)

	def on_update_after_submit(self):
		update_employee_contracts(self.employee)

	def on_cancel(self):
		update_employee_contracts(self.employee)

	def validate_dates(self):
		if self.end_date and getdate(self.end_date) < getdate(self.start_date):
			frappe.throw(_("End Date cannot be before Start Date."))

	def validate_notice_period(self):
		# "Mandatory Depends On" is only checked in the form
		if self.notice_period and not self.notice_period_unit:
			frappe.throw(_("Please set the Notice Period Unit."))

	def validate_unique_weekdays(self):
		weekdays = [row.weekday for row in self.working_time_per_weekday]
		duplicates = [weekday for weekday in WEEKDAYS if weekdays.count(weekday) > 1]
		if duplicates:
			frappe.throw(
				_("Each weekday can appear only once in Working Time per Weekday: {0}").format(
					", ".join(_(weekday) for weekday in duplicates)
				)
			)

	def set_revision(self):
		if self.contract_type != "Revision":
			self.revision = 0
			return

		if self.revision:
			return

		revisions = frappe.get_all(
			"Employment Contract",
			filters={"employee": self.employee, "docstatus": ("<", 2), "name": ("!=", self.name)},
			pluck="revision",
		)
		self.revision = max(revisions, default=0) + 1

	def warn_about_duplicate_revision(self):
		if self.contract_type != "Revision":
			return

		duplicate = frappe.db.exists(
			"Employment Contract",
			{
				"employee": self.employee,
				"contract_type": "Revision",
				"revision": self.revision,
				"docstatus": ("<", 2),
				"name": ("!=", self.name),
			},
		)
		if duplicate:
			frappe.msgprint(
				_("Revision {0} already exists for this employee: {1}").format(
					self.revision, get_link_to_form("Employment Contract", duplicate)
				),
				indicator="orange",
				title=_("Duplicate Revision"),
			)

	def validate_unique_start_date(self):
		"""The contract with the latest start date is the valid one, so start dates must differ."""
		same_start = frappe.db.exists(
			"Employment Contract",
			{
				"employee": self.employee,
				"start_date": self.start_date,
				"docstatus": 1,
				"name": ("!=", self.name),
			},
		)
		if same_start:
			frappe.throw(
				_("{0} of this employee has the same Start Date.").format(
					get_link_to_form("Employment Contract", same_start)
				)
			)

	@property
	def earliest_end_date(self) -> datetime.date | None:
		"""Return the end of the employment, if notice is given today."""
		if self.status != "Active":
			return None

		today = getdate()
		in_probation = today < add_months(self.get_employment_start(), self.probation_months or 0)
		if in_probation:
			# § 622 (3) BGB
			return get_notice_end_date(today, 2, "Weeks", "Any Day")

		if not self.notice_period:
			return None

		return get_notice_end_date(today, self.notice_period, self.notice_period_unit, self.notice_period_to)

	def get_employment_start(self) -> datetime.date:
		"""Return the start of the employment that this contract belongs to. A revision continues it."""
		contracts = frappe.get_all(
			"Employment Contract",
			filters={"employee": self.employee, "docstatus": 1, "start_date": ("<", self.start_date)},
			fields=["start_date", "end_date"],
			order_by="start_date",
		)
		contracts.append(frappe._dict(start_date=getdate(self.start_date), end_date=None))
		return get_employments(contracts)[-1].start

	def create_holiday_list_assignment(self):
		"""HRMS reads the holiday list of an employee from Holiday List Assignment."""
		if not self.holiday_list or "hrms" not in frappe.get_installed_apps():
			return

		start_date = getdate(self.start_date)
		existing_holiday_list = frappe.db.get_value(
			"Holiday List Assignment",
			{"assigned_to": self.employee, "from_date": start_date, "docstatus": 1},
			"holiday_list",
		)
		if existing_holiday_list == self.holiday_list:
			return

		list_start, list_end = frappe.db.get_value(
			"Holiday List", self.holiday_list, ["from_date", "to_date"]
		)
		problem = None
		if existing_holiday_list:
			problem = _("Holiday List {0} is already assigned from the Start Date.").format(
				existing_holiday_list
			)
		elif not list_start <= start_date <= list_end:
			problem = _("The Start Date is outside of Holiday List {0}.").format(self.holiday_list)

		if problem:
			frappe.msgprint(
				_("No Holiday List Assignment was created.") + " " + problem,
				indicator="orange",
				title=_("Holiday List not assigned"),
			)
			return

		assignment = frappe.new_doc("Holiday List Assignment")
		assignment.applicable_for = "Employee"
		assignment.assigned_to = self.employee
		assignment.holiday_list = self.holiday_list
		assignment.from_date = start_date
		# whoever may submit the contract, may assign its holiday list
		assignment.flags.ignore_permissions = True
		assignment.insert()
		assignment.submit()


def get_notice_end_date(notice_date: datetime.date, period: int, unit: str, to: str) -> datetime.date:
	"""Return the last day of the employment, for example for "3 months to the end of the quarter"."""
	end_date = getdate(add_to_date(notice_date, **{unit.lower(): period}))
	if to == "15th or End of Month":
		return end_date.replace(day=15) if end_date.day <= 15 else getdate(get_last_day(end_date))
	if to == "End of Month":
		return getdate(get_last_day(end_date))
	if to == "End of Quarter":
		return get_quarter_ending(end_date)
	if to == "End of Year":
		return get_year_ending(end_date)

	return end_date


def get_status(
	start_date: datetime.date,
	end_date: datetime.date | None,
	next_start_date: datetime.date | None,
	today: datetime.date,
) -> str:
	"""Return the status of a contract. `next_start_date` is the start of the following contract."""
	if start_date > today:
		return "Planned"

	next_has_started = next_start_date and next_start_date <= today
	ended_before_next = end_date and next_start_date and end_date < next_start_date
	if next_has_started and not ended_before_next:
		return "Superseded"

	if end_date and end_date < today:
		return "Ended"

	return "Active"


def update_employee_contracts(employee: str):
	"""Set the status of all contracts of the employee, then update what depends on them."""
	contracts = frappe.get_all(
		"Employment Contract",
		filters={"employee": employee, "docstatus": 1},
		fields=[
			"name",
			"start_date",
			"end_date",
			"status",
			"holiday_list",
			"vacation_days_per_year",
			"burlg_for_all_vacation_days",
		],
		order_by="start_date",
	)
	for contract in contracts:
		contract.working_days_per_week = frappe.db.count(
			"Weekday Working Time", {"parent": contract.name, "working_time": (">", 0)}
		)

	today = getdate()
	next_contracts = [*contracts[1:], None]
	for contract, next_contract in zip(contracts, next_contracts, strict=False):
		next_start_date = next_contract.start_date if next_contract else None
		status = get_status(contract.start_date, contract.end_date, next_start_date, today)
		if status != contract.status:
			frappe.db.set_value("Employment Contract", contract.name, "status", status)
			contract.status = status

	# the latest started contract is "Active" or has just "Ended"
	started_contracts = [contract for contract in contracts if contract.start_date <= today]
	if started_contracts:
		update_employee(employee, started_contracts[-1])

	leave_type = frappe.db.get_single_value("ERPNext Germany Settings", "vacation_leave_type")
	if leave_type:
		last_start_year = max((contract.start_date.year for contract in contracts), default=today.year)
		for year in range(today.year, max(today.year, last_start_year) + 1):
			create_leave_allocation(employee, leave_type, contracts, year)


def update_employee(employee: str, contract: dict):
	doc = frappe.get_doc("Employee", employee)
	holiday_list = contract.holiday_list or doc.holiday_list
	if doc.contract_end_date == contract.end_date and doc.holiday_list == holiday_list:
		return

	doc.contract_end_date = contract.end_date
	doc.holiday_list = holiday_list
	doc.save()


def create_leave_allocation(employee: str, leave_type: str, contracts: list[dict], year: int):
	"""Create the vacation of the calendar year. Existing allocations are never changed."""
	year_start = datetime.date(year, 1, 1)
	year_end = datetime.date(year, 12, 31)
	vacation_days = get_vacation_days(contracts, year)
	allocated_days = frappe.get_all(
		"Leave Allocation",
		filters={
			"employee": employee,
			"leave_type": leave_type,
			"docstatus": 1,
			"from_date": ("<=", year_end),
			"to_date": (">=", year_start),
		},
		pluck="new_leaves_allocated",
	)
	if allocated_days:
		if flt(sum(allocated_days), 2) != vacation_days:
			frappe.msgprint(
				_(
					"The contracts of employee {0} give {1} days of {2} in {3}, but {4} days are allocated."
				).format(employee, vacation_days, leave_type, year, flt(sum(allocated_days), 2)),
				indicator="orange",
				title=_("Leave Allocation differs"),
			)
		return

	if not vacation_days:
		return

	allocation = frappe.new_doc("Leave Allocation")
	allocation.employee = employee
	allocation.leave_type = leave_type
	employments = [e for e in get_employments(contracts) if not e.end or e.end >= year_start]
	allocation.from_date = max(year_start, employments[0].start)
	allocation.to_date = year_end
	allocation.new_leaves_allocated = vacation_days
	allocation.insert()
	allocation.submit()


def get_vacation_days(contracts: list[dict], year: int) -> float:
	"""Return the vacation of the calendar year as per §§ 4 and 5 BUrlG.

	The rules apply to all vacation days of the contract, not only to the legal minimum.
	"""
	vacation_days = sum(
		get_vacation_days_of_employment(contracts, employment, year)
		for employment in get_employments(contracts)
	)
	# § 5 (2) BUrlG: at least half a day becomes a full day
	if vacation_days % 1 >= 0.5:
		return math.ceil(vacation_days)

	return flt(vacation_days, 2)


def get_employments(contracts: list[dict]) -> list[dict]:
	"""Return the periods of employment. Contracts that follow each other without a gap are one period.

	`contracts` must be sorted by start date.
	"""
	employments = []
	for contract in contracts:
		employment = employments[-1] if employments else None
		if employment and (not employment.end or contract.start_date <= add_days(employment.end, 1)):
			employment.end = contract.end_date  # the latest contract is the valid one
		else:
			employments.append(frappe._dict(start=contract.start_date, end=contract.end_date))

	return employments


def get_vacation_days_of_employment(contracts: list[dict], employment: dict, year: int) -> float:
	year_start = datetime.date(year, 1, 1)
	year_end = datetime.date(year, 12, 31)
	start = max(employment.start, year_start)
	end = min(employment.end or year_end, year_end)
	if start > end:
		return 0

	# § 5 (1) BUrlG: 1/12 for every full month of employment
	full_months = []
	while add_months(start, len(full_months) + 1) <= add_days(end, 1):
		full_months.append(add_months(start, len(full_months)))

	vacation_days = sum(get_valid_contract(contracts, date).vacation_days_per_year for date in full_months)
	if not has_full_entitlement(employment, year):
		return vacation_days / 12

	# one contract per calendar month, also for the months outside of the employment
	month_starts = [datetime.date(year, month, 1) for month in range(1, 13)]
	dates = [min(max(month_start, start), end) for month_start in month_starts]
	full_vacation_days = sum(get_full_vacation_days(get_valid_contract(contracts, date)) for date in dates)
	return max(vacation_days, full_vacation_days) / 12


def get_full_vacation_days(contract: dict) -> float:
	"""Return the vacation days per year that are not reduced for a part of the year."""
	if contract.burlg_for_all_vacation_days:
		return contract.vacation_days_per_year

	# § 3 BUrlG: 24 days for 6 working days per week, which is 4 weeks
	legal_vacation_days = 4 * contract.working_days_per_week
	return min(contract.vacation_days_per_year, legal_vacation_days)


def has_full_entitlement(employment: dict, year: int) -> bool:
	"""Return True if the employee gets the vacation of the whole year, although employed for a part only."""
	year_end = datetime.date(year, 12, 31)
	# § 4 BUrlG: the full entitlement needs six months of employment
	waiting_time_end = add_days(add_months(employment.start, 6), -1)
	leaves_in_year = employment.end and employment.end <= year_end
	if leaves_in_year:
		# § 5 (1) b, c BUrlG: partial, if leaving within the waiting time or in the first half of the year
		return employment.end > waiting_time_end and employment.end >= datetime.date(year, 7, 1)

	# § 5 (1) a BUrlG: partial, if the waiting time does not end within the year
	return waiting_time_end < year_end


def get_valid_contract(contracts: list[dict], date: datetime.date) -> dict | None:
	"""Return the contract with the latest start date up to `date`, unless it has ended.

	`contracts` must be sorted by start date.
	"""
	started_contracts = [contract for contract in contracts if contract.start_date <= date]
	if not started_contracts:
		return None

	contract = started_contracts[-1]
	if contract.end_date and contract.end_date < date:
		return None

	return contract


def get_working_time_per_day(
	employee: str, from_date: datetime.date, to_date: datetime.date
) -> dict[datetime.date, float]:
	"""Return the working time in seconds for each date that a contract covers.

	Holidays and leave are not considered. The Working Time app reads this through the hook
	`working_time_per_day`.
	"""
	contracts = frappe.get_all(
		"Employment Contract",
		filters={"employee": employee, "docstatus": 1, "start_date": ("<=", to_date)},
		fields=["name", "start_date", "end_date"],
		order_by="start_date",
	)
	for contract in contracts:
		weekday_rows = frappe.get_all(
			"Weekday Working Time",
			filters={"parenttype": "Employment Contract", "parent": contract.name},
			fields=["weekday", "working_time"],
		)
		contract.working_time_per_weekday = {row.weekday: row.working_time or 0 for row in weekday_rows}

	working_time_per_day = {}
	for offset in range((to_date - from_date).days + 1):
		date = from_date + datetime.timedelta(days=offset)
		contract = get_valid_contract(contracts, date)
		if contract:
			weekday = WEEKDAYS[date.weekday()]
			working_time_per_day[date] = contract.working_time_per_weekday.get(weekday, 0)

	return working_time_per_day


def update_all_employee_contracts():
	"""Daily: contracts start and end by date, without anybody saving them."""
	employees = frappe.get_all(
		"Employment Contract",
		filters={"docstatus": 1, "status": ("in", ["Planned", "Active"])},
		pluck="employee",
		distinct=True,
	)
	for employee in employees:
		frappe.db.savepoint("employment_contract")
		try:
			update_employee_contracts(employee)
		except Exception:
			# One failing employee must not keep the others from being updated.
			frappe.db.rollback(save_point="employment_contract")
			frappe.log_error(
				"Employment Contract Error", reference_doctype="Employee", reference_name=employee
			)
		else:
			frappe.db.release_savepoint("employment_contract")
