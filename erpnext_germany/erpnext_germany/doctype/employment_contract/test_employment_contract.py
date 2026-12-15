# Copyright (c) 2024, ALYF GmbH and Contributors
# See license.txt

from unittest import skipUnless

import frappe
from erpnext.setup.doctype.employee.test_employee import make_employee
from frappe.tests.classes.context_managers import freeze_time
from frappe.utils import add_days, add_years, getdate

from erpnext_germany.erpnext_germany.doctype.employment_contract.employment_contract import (
	WEEKDAYS,
	get_notice_end_date,
	get_vacation_days,
	get_working_time_per_day,
	update_all_employee_contracts,
)
from erpnext_germany.tests.utils import ERPNextGermanyTestSuite

COMPANY = "_Test Company"
LEAVE_TYPE = "_Test Vacation"
HOUR = 60 * 60


class IntegrationTestEmploymentContract(ERPNextGermanyTestSuite):
	def setUp(self):
		self.employee = make_employee("employment-contract@example.com", company=COMPANY)
		self.today = getdate()

	def test_name_and_personal_data_come_from_employee(self):
		employee = frappe.get_doc("Employee", self.employee)

		first = make_contract(self.employee, self.today, submit=False)
		second = make_contract(self.employee, self.today, submit=False, first_name="Changed")

		self.assertTrue(first.name.startswith(f"{self.employee}-"))
		self.assertNotEqual(first.name, second.name)
		self.assertEqual(first.employee_name, employee.employee_name)
		self.assertEqual(first.first_name, employee.first_name)
		self.assertEqual(first.birthday, employee.date_of_birth)
		self.assertEqual(second.first_name, "Changed")

	def test_latest_started_contract_is_active(self):
		first = make_contract(self.employee, add_years(self.today, -2))
		self.assertEqual(first.status, "Active")

		second = make_contract(self.employee, add_years(self.today, -1), contract_type="Revision")
		planned = make_contract(self.employee, add_days(self.today, 1), contract_type="Revision")

		self.assertEqual(get_status(first), "Superseded")
		self.assertEqual(get_status(second), "Active")
		self.assertEqual(get_status(planned), "Planned")

	def test_end_date_can_be_set_after_submit(self):
		contract = make_contract(self.employee, add_years(self.today, -1))

		contract.end_date = add_days(self.today, -1)
		contract.save()
		self.assertEqual(get_status(contract), "Ended")

		contract.end_date = add_years(self.today, -2)
		self.assertRaises(frappe.ValidationError, contract.save)

	def test_planned_contract_starts_without_being_saved(self):
		contract = make_contract(self.employee, add_days(self.today, 1))
		self.assertEqual(get_status(contract), "Planned")

		with freeze_time(add_days(self.today, 1)):
			update_all_employee_contracts()

		self.assertEqual(get_status(contract), "Active")

	def test_cancelled_contract_no_longer_supersedes(self):
		first = make_contract(self.employee, add_years(self.today, -2))
		second = make_contract(self.employee, add_years(self.today, -1), contract_type="Revision")
		self.assertEqual(get_status(first), "Superseded")

		second.cancel()
		self.assertEqual(get_status(first), "Active")

	def test_only_contract_can_be_cancelled(self):
		contract = make_contract(self.employee, self.today)

		contract.cancel()
		self.assertEqual(contract.docstatus, 2)

	def test_start_date_must_be_unique_per_employee(self):
		make_contract(self.employee, self.today)
		duplicate = make_contract(self.employee, self.today, submit=False)

		self.assertRaises(frappe.ValidationError, duplicate.submit)

	def test_weekday_must_be_unique(self):
		monday = {"weekday": "Monday", "working_time": 4 * HOUR}

		self.assertRaises(
			frappe.ValidationError,
			make_contract,
			self.employee,
			self.today,
			submit=False,
			working_time_per_weekday=[monday, monday],
		)

	def test_revision_counter(self):
		make_contract(self.employee, add_years(self.today, -2))
		first_revision = make_contract(self.employee, add_years(self.today, -1), contract_type="Revision")
		self.assertEqual(first_revision.revision, 1)

		frappe.clear_messages()
		duplicate = make_contract(self.employee, self.today, contract_type="Revision", revision=1)
		self.assertEqual(duplicate.revision, 1)
		messages = [message.message for message in frappe.get_message_log()]
		self.assertTrue(any(first_revision.name in message for message in messages))

	def test_active_contract_updates_employee(self):
		holiday_list = make_holiday_list()
		end_date = add_years(self.today, 1)

		make_contract(self.employee, self.today, end_date=end_date, holiday_list=holiday_list)

		employee = frappe.get_doc("Employee", self.employee)
		self.assertEqual(employee.holiday_list, holiday_list)
		self.assertEqual(employee.contract_end_date, end_date)

	@skipUnless("hrms" in frappe.get_installed_apps(), "Holiday List Assignment is part of HRMS")
	def test_holiday_list_is_assigned_from_start_date(self):
		holiday_list = make_holiday_list()

		make_contract(self.employee, self.today, holiday_list=holiday_list)
		self.assertEqual(get_holiday_list_assignments(self.employee), [self.today])

		# the holiday list does not cover the start date: warn instead of assigning
		frappe.clear_messages()
		make_contract(self.employee, add_years(self.today, -2), holiday_list=holiday_list)
		self.assertEqual(get_holiday_list_assignments(self.employee), [self.today])
		messages = [message.message for message in frappe.get_message_log()]
		self.assertTrue(any("No Holiday List Assignment" in message for message in messages))

	def test_notice_period(self):
		notice_date = getdate("2026-01-20")
		for period, unit, to, end_date in (
			(14, "Days", "Any Day", "2026-02-03"),
			(4, "Weeks", "15th or End of Month", "2026-02-28"),
			(3, "Weeks", "15th or End of Month", "2026-02-15"),
			(1, "Months", "End of Month", "2026-02-28"),
			(3, "Months", "End of Quarter", "2026-06-30"),
			(6, "Months", "End of Year", "2026-12-31"),
		):
			with self.subTest(period=period, unit=unit, to=to):
				self.assertEqual(get_notice_end_date(notice_date, period, unit, to), getdate(end_date))

	def test_revision_does_not_restart_probation(self):
		terms = {"notice_period": 3, "notice_period_unit": "Months", "probation_months": 6}
		make_contract(self.employee, add_years(self.today, -2), **terms)

		revision = make_contract(self.employee, self.today, contract_type="Revision", **terms)

		self.assertGreater(revision.earliest_end_date, add_days(self.today, 80))

	def test_notice_period_needs_a_unit(self):
		contract = make_contract(self.employee, self.today, submit=False)
		contract.notice_period = 3
		contract.notice_period_unit = None

		self.assertRaises(frappe.ValidationError, contract.save)

	def test_notice_period_is_two_weeks_during_probation(self):
		terms = {"notice_period": 3, "notice_period_unit": "Months", "notice_period_to": "End of Month"}
		in_probation = make_contract(self.employee, add_days(self.today, -30), probation_months=6, **terms)
		self.assertEqual(in_probation.earliest_end_date, add_days(self.today, 14))

		only_probation = make_contract(self.employee, add_days(self.today, -20), probation_months=6)
		self.assertEqual(only_probation.earliest_end_date, add_days(self.today, 14))

		after_probation = make_contract(self.employee, self.today, contract_type="Revision", **terms)
		self.assertGreater(after_probation.earliest_end_date, add_days(self.today, 80))

	def test_ended_contract_updates_employee(self):
		contract = make_contract(self.employee, add_years(self.today, -1))
		end_date = add_days(self.today, -1)

		contract.end_date = end_date
		contract.save()

		self.assertEqual(frappe.db.get_value("Employee", self.employee, "contract_end_date"), end_date)

	@skipUnless("hrms" in frappe.get_installed_apps(), "Holiday List Assignment is part of HRMS")
	def test_hr_user_can_submit_contract_with_holiday_list(self):
		holiday_list = make_holiday_list()
		user = frappe.get_doc("User", "employment-contract@example.com")
		user.add_roles("HR User")

		with self.set_user(user.name):
			make_contract(self.employee, self.today, holiday_list=holiday_list)

		self.assertEqual(get_holiday_list_assignments(self.employee), [self.today])

	def test_vacation_days_when_employment_starts(self):
		first_half = [contract("2026-04-01", None, 30)]
		self.assertEqual(get_vacation_days(first_half, 2026), 30)

		second_half = [contract("2026-07-01", None, 30)]
		self.assertEqual(get_vacation_days(second_half, 2026), 15)
		self.assertEqual(get_vacation_days(second_half, 2027), 30)

		# 4 full months from the 15th of August, 9.33 days are not rounded
		self.assertEqual(get_vacation_days([contract("2026-08-15", None, 28)], 2026), 9.33)
		# 5 full months, 11.67 days become 12
		self.assertEqual(get_vacation_days([contract("2026-08-01", None, 28)], 2026), 12)

	def test_vacation_days_when_employment_ends(self):
		within_waiting_time = [contract("2026-02-01", "2026-05-31", 30)]
		self.assertEqual(get_vacation_days(within_waiting_time, 2026), 10)

		first_half = [contract("2020-01-01", "2026-03-31", 30)]
		self.assertEqual(get_vacation_days(first_half, 2026), 8)  # 7.5 days become 8
		self.assertEqual(get_vacation_days(first_half, 2027), 0)

		second_half = [contract("2020-01-01", "2026-09-30", 30)]
		self.assertEqual(get_vacation_days(second_half, 2026), 30)

	def test_vacation_days_above_legal_minimum_can_be_reduced(self):
		start_in_first_half = [contract("2026-04-01", None, 30, burlg_for_all_vacation_days=0)]
		# 9 months with 2.5 days each, 22.5 days become 23
		self.assertEqual(get_vacation_days(start_in_first_half, 2026), 23)
		self.assertEqual(get_vacation_days(start_in_first_half, 2027), 30)

		# 2 months with 2.5 days each are less than the legal minimum of 20 days for 5 days per week
		late_start = [contract("2026-06-01", "2026-12-31", 30, burlg_for_all_vacation_days=0)]
		self.assertEqual(get_vacation_days(late_start, 2026), 20)

		end_in_second_half = [contract("2020-01-01", "2026-07-31", 30, burlg_for_all_vacation_days=0)]
		self.assertEqual(get_vacation_days(end_in_second_half, 2026), 20)

	def test_vacation_days_follow_the_revisions(self):
		contracts = [contract("2020-01-01", None, 24), contract("2026-07-01", None, 30)]
		self.assertEqual(get_vacation_days(contracts, 2025), 24)
		self.assertEqual(get_vacation_days(contracts, 2026), 27)
		self.assertEqual(get_vacation_days(contracts, 2027), 30)

	def test_vacation_days_start_again_after_a_gap(self):
		contracts = [contract("2020-01-01", "2026-03-31", 24), contract("2026-09-01", None, 30)]
		# 3 months with 2 days each, then 4 months with 2.5 days each
		self.assertEqual(get_vacation_days(contracts, 2026), 16)

	@skipUnless("hrms" in frappe.get_installed_apps(), "Leave Allocation is part of HRMS")
	def test_leave_allocation_is_created_once(self):
		make_leave_type()
		frappe.db.set_single_value("ERPNext Germany Settings", "vacation_leave_type", LEAVE_TYPE)
		year_start = self.today.replace(month=1, day=1)

		make_contract(self.employee, add_years(year_start, -1), vacation_days_per_year=30)
		allocation = get_leave_allocations(self.employee)[0]
		self.assertEqual(allocation.new_leaves_allocated, 30)
		self.assertEqual(allocation.from_date, year_start)
		self.assertEqual(allocation.to_date, year_start.replace(month=12, day=31))

		# a revision does not change the existing allocation
		revision_start = year_start.replace(month=7)
		make_contract(self.employee, revision_start, contract_type="Revision", vacation_days_per_year=24)
		self.assertEqual(len(get_leave_allocations(self.employee)), 1)
		self.assertEqual(get_leave_allocations(self.employee)[0].new_leaves_allocated, 30)

	def test_working_time_per_day_follows_the_revisions(self):
		employee = make_employee("working-time-per-day@example.com", company=COMPANY)
		monday = getdate("2026-01-05")
		next_monday = getdate("2026-01-12")
		full_time = [{"weekday": day, "working_time": 8 * HOUR} for day in WEEKDAYS[:5]]
		part_time = [{"weekday": day, "working_time": 6 * HOUR} for day in WEEKDAYS[:4]]

		make_contract(employee, monday, working_time_per_weekday=full_time)
		make_contract(
			employee,
			next_monday,
			contract_type="Revision",
			end_date=add_days(next_monday, 4),
			working_time_per_weekday=part_time,
		)

		working_time = get_working_time_per_day(employee, add_days(monday, -1), add_days(next_monday, 5))

		self.assertNotIn(add_days(monday, -1), working_time)  # before the first contract
		self.assertEqual(working_time[monday], 8 * HOUR)
		self.assertEqual(working_time[add_days(monday, 5)], 0)  # Saturday
		self.assertEqual(working_time[next_monday], 6 * HOUR)
		self.assertEqual(working_time[add_days(next_monday, 4)], 0)  # Friday is not in the revision
		self.assertNotIn(add_days(next_monday, 5), working_time)  # after the end date


def make_contract(employee, start_date, submit=True, **kwargs):
	contract = frappe.new_doc("Employment Contract")
	contract.employee = employee
	contract.company = COMPANY
	contract.start_date = start_date
	contract.update(kwargs)
	contract.insert()
	if submit:
		contract.submit()

	return contract


def get_status(contract):
	return frappe.db.get_value("Employment Contract", contract.name, "status")


def make_holiday_list():
	holiday_list = frappe.new_doc("Holiday List")
	holiday_list.holiday_list_name = "_Test Employment Contract"
	holiday_list.from_date = getdate().replace(month=1, day=1)
	holiday_list.to_date = getdate().replace(month=12, day=31)
	return holiday_list.insert().name


def make_leave_type():
	leave_type = frappe.new_doc("Leave Type")
	leave_type.leave_type_name = LEAVE_TYPE
	leave_type.insert()


def get_leave_allocations(employee):
	return frappe.get_all(
		"Leave Allocation",
		filters={"employee": employee, "leave_type": LEAVE_TYPE, "docstatus": 1},
		fields=["new_leaves_allocated", "from_date", "to_date"],
	)


def get_holiday_list_assignments(employee):
	return frappe.get_all(
		"Holiday List Assignment", filters={"assigned_to": employee, "docstatus": 1}, pluck="from_date"
	)


def contract(start_date, end_date, vacation_days_per_year, burlg_for_all_vacation_days=1):
	return frappe._dict(
		start_date=getdate(start_date),
		end_date=getdate(end_date) if end_date else None,
		vacation_days_per_year=vacation_days_per_year,
		burlg_for_all_vacation_days=burlg_for_all_vacation_days,
		working_days_per_week=5,
	)
