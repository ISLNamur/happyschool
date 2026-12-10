# This file is part of HappySchool.
#
# HappySchool is the legal property of its developers, whose names
# can be found in the AUTHORS file distributed with this source
# distribution.
#
# HappySchool is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# HappySchool is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with HappySchool.  If not, see <http://www.gnu.org/licenses/>.

import csv
import re
from typing import Union, TextIO
from datetime import date
from django.views.generic.dates import timezone_today
from unidecode import unidecode

from django.core.exceptions import ObjectDoesNotExist, MultipleObjectsReturned
from django.utils import timezone
from django.conf import settings
from django.contrib.auth.models import User, Group

from core.models import (
    ScholarYearModel,
    StudentLevelCourseModel,
    StudentLevelModel,
    StudentModel,
    TeachingModel,
    ClasseModel,
    AdditionalStudentInfo,
    ResponsibleModel,
    CourseModel,
    GivenCourseModel,
    StudentRelativeModel,
    ContactModel,
    GENDER_FEMALE,
    GENDER_MALE,
)
from core.ldap import get_ldap_connection, get_django_dict_from_ldap
from core.utilities import get_current_scholar_year


class ImportBase:
    """Base class to import students and responsible"""

    sync_course = True

    def __init__(self, teaching: TeachingModel, scholar_year: ScholarYearModel = None) -> None:
        self.teaching = teaching
        self.scholar_year = scholar_year if scholar_year else get_current_scholar_year()

    def _sync(self, iterable) -> None:
        pass

    """Get value from an entry."""

    def get_value(self, entry: object, column: str) -> Union[int, str, date, None]:
        try:
            return self.format_value(entry[column], column)
        except KeyError:
            return None

    """Handle different entry format."""

    def format_value(self, value: Union[int, str], column: str) -> Union[int, date, str, None]:
        return value

    """Print progress"""

    def print_log(self, log: str) -> None:
        print(log)


class ImportResponsible(ImportBase):
    """Base class for importing responsibles."""

    search_login_directory = False
    ldap_unique_attr = "matricule"
    has_inactivity = False
    ldap_connection = None
    username_attribute = "username"
    base_dn = None

    def __init__(self, teaching: TeachingModel, scholar_year: ScholarYearModel = None) -> None:
        super().__init__(teaching, scholar_year)

    def get_responsible(self, entry):
        matricule = int(self.get_value(entry, "matricule"))
        if not matricule:
            return None
        try:
            return ResponsibleModel.objects.get(matricule=matricule)
        except ObjectDoesNotExist:
            return ResponsibleModel(matricule=matricule)

    def _sync(self, iterable) -> None:
        if not self.teaching:
            self.print_log("teaching is missing, aborting.")
            return
        processed = 0
        resp_synced = set()
        if self.search_login_directory:
            self.ldap_connection = get_ldap_connection()
            self.base_dn = settings.AUTH_LDAP_USER_SEARCH.base_dn
        self.print_log("Importing responsibles…(%s)" % self.teaching.display_name)
        for entry in iterable:
            # First check mandatory field.
            first_name = self.get_value(entry, "first_name")
            if not first_name:
                self.print_log("No first name found, skipping responsible.")
                continue
            last_name = self.get_value(entry, "last_name")
            if not last_name:
                self.print_log("No last name found, skipping responsible.")
                continue
            resp = self.get_responsible(entry)
            if not resp:
                self.print_log("No unique identifier found, skipping responsible.")
                continue
            if not resp.is_sync:
                self.print_log(f"Is not synced, skipping responsible {resp.fullname}.")
                continue
            username = self.get_value(entry, self.username_attribute)
            if self.search_login_directory:
                matricule = self.get_value(entry, "matricule")
                self.ldap_connection.search(
                    self.base_dn, "(%s=%i)" % (self.ldap_unique_attr, matricule), attributes="*"
                )
                for r in self.ldap_connection.response:
                    ldap_info = get_django_dict_from_ldap(r)
                    username = ldap_info["username"]
            if username and len(username.strip(" ")) > 0:
                try:
                    user = User.objects.get(username=username)
                except ObjectDoesNotExist:
                    user = User.objects.create_user(username)
                user.last_name = last_name
                user.first_name = first_name

                if "email" in self.username_attribute:
                    user.email = user.username
                user.save()
                resp.user = user

            resp.first_name = first_name
            resp.last_name = last_name
            resp.inactive_from = None
            resp.save()

            resp.teaching.add(self.teaching)

            if self.has_inactivity:
                inactive_from = self.get_value(entry, "inactive_from")
                if inactive_from:
                    resp.inactive_from = timezone.make_aware(
                        timezone.datetime.combine(inactive_from, timezone.datetime.min.time())
                    )
                else:
                    resp.inactive_from = None

            educ_group = Group.objects.get(name="educateur")
            is_educator = self.get_value(entry, "is_educator")
            if is_educator:
                resp.is_educator = True
                if resp.user:
                    educ_group.user_set.add(resp.user)
            teach_group = Group.objects.get(name="professeur")
            is_teacher = self.get_value(entry, "is_teacher")
            if is_teacher:
                resp.is_teacher = True
                if resp.user:
                    teach_group.user_set.add(resp.user)

            # Update classes and course only for teachers
            if is_teacher:
                # Check if responsible's classes already exists.
                if resp.matricule not in resp_synced:
                    resp.classe.remove(*resp.classe.filter(teaching=self.teaching))
                    resp.courses.remove(*resp.courses.filter(course__teaching=self.teaching))
                classe = self.get_value(entry, "classe")
                if classe and type(classe) != list:
                    classe = [classe]
                if classe:
                    for c in classe:
                        if len(c) < 2:
                            continue
                        try:
                            classe_model = ClasseModel.objects.get(
                                year=int(c[0]), letter=c[1:].lower(), teaching=self.teaching
                            )
                        except ObjectDoesNotExist:
                            classe_model = ClasseModel(
                                year=int(c[0]), letter=c[1:].lower(), teaching=self.teaching
                            )
                            classe_model.save()
                        resp.classe.add(classe_model)

                courses = self.get_value(entry, "courses") if self.sync_course else None
                if courses and type(courses) != list:
                    courses = [courses]
                if courses:
                    for c in courses:
                        try:
                            course_model = CourseModel.objects.get(id=c["id"])
                            course_model.short_name = c["short_name"]
                            course_model.long_name = c["long_name"]
                            course_model.save()
                        except ObjectDoesNotExist:
                            course_model = CourseModel(
                                id=c["id"],
                                short_name=c["short_name"],
                                long_name=c["long_name"],
                                teaching=self.teaching,
                            )
                            course_model.save()
                        try:
                            given_course = GivenCourseModel.objects.get(
                                course=course_model, group=c["group"]
                            )
                        except ObjectDoesNotExist:
                            given_course = GivenCourseModel(course=course_model, group=c["group"])
                            given_course.save()
                        resp.courses.add(given_course)

                # Check if responsible's tenures already exists.
                if resp.matricule not in resp_synced:
                    resp.tenure.clear()
                tenure = self.get_value(entry, "tenure")
                if tenure:
                    if type(tenure) == str:
                        tenure = [tenure]
                    for t in tenure:
                        try:
                            tenure_model = ClasseModel.objects.get(
                                year=int(t[0]), letter=t[1:].lower(), teaching=self.teaching
                            )
                        except ObjectDoesNotExist:
                            tenure_model = ClasseModel(
                                year=int(t[0]), letter=t[1:].lower(), teaching=self.teaching
                            )
                            tenure_model.save()
                        resp.tenure.add(tenure_model)
                        resp.classe.add(tenure_model)

            email = self.get_value(entry, "email")
            email_school = self.get_value(entry, "email_school")
            if email:
                resp.email = email
            if email_school:
                resp.email_school = email_school

            birth_date = self.get_value(entry, "birth_date")
            if birth_date:
                resp.birth_date = birth_date

            resp.save()
            if not resp.matricule in resp_synced:
                processed += 1
                if processed % 50 == 0:
                    self.print_log(processed)
            if is_teacher:
                resp_synced.add(resp.matricule)

        # Set inactives teachers.
        if len(resp_synced) != 0:
            self.print_log("Set inactive teachers…")
            all_resp = ResponsibleModel.objects.filter(
                teaching=self.teaching, is_teacher=True, is_sync=True
            )
            for r in all_resp:
                if r.matricule not in resp_synced:
                    if not self.has_inactivity:
                        r.inactive_from = timezone.make_aware(timezone.datetime.now())
                        r.classe.clear()
                        r.tenure.clear()
                        r.courses.clear()
                        r.save()
                    else:
                        r.delete()

        self.print_log("Import done.")

    def format_value(self, value: Union[int, str], column: str) -> Union[int, str, date, None]:
        if column == "birth_date":
            if type(value) == int:
                # Ignore dummy values
                if value == 19000000 or value < 19900000:
                    return date.today()
                return date(
                    year=int(str(value)[:4]), month=int(str(value)[4:6]), day=int(str(value)[6:])
                )
            elif type(value) == str:
                if "-" in value:
                    return value
                if "/" in value:
                    return date(
                        year=int(str(value)[6:11]), month=int(value[3:5]), day=int(value[:2])
                    )

        return value


class ImportResponsibleLDAP(ImportResponsible):
    search_login_directory = False
    has_inactivity = True

    def __init__(self, teaching: TeachingModel, scholar_year: ScholarYearModel = None) -> None:
        super().__init__(teaching=teaching, scholar_year=scholar_year)
        self.connection = get_ldap_connection()
        self.base_dn = settings.AUTH_LDAP_USER_SEARCH.base_dn

    def sync(self):
        self.connection.search(
            self.base_dn,
            "(&(objectClass=responsible)(enseignement=%s))" % self.teaching.name,
            attributes="*",
        )
        ldap_entries = map(lambda entry: get_django_dict_from_ldap(entry), self.connection.response)
        super()._sync(ldap_entries)

    def get_responsible(self, entry):
        matricule = int(self.get_value(entry, "matricule"))
        if not matricule:
            return None

        try:
            return ResponsibleModel.objects.get(matricule=matricule)
        except ObjectDoesNotExist:
            # It may happen that responsible has a temporary matricule, search by email instead.
            try:
                email = self.get_value(entry, "email")
                if not email:
                    raise
                resp = ResponsibleModel.objects.get(email=email)
                # Set definitive matricule.
                resp.matricule = matricule
                return resp
            except ObjectDoesNotExist:
                return ResponsibleModel(matricule=matricule)


class ImportResponsibleCSV(ImportResponsible):
    def __init__(
        self,
        teaching: TeachingModel,
        column_map: dict = None,
        column_index: dict = None,
        is_teacher: bool = False,
        is_educator: bool = False,
        scholar_year: ScholarYearModel = None,
    ) -> None:
        super().__init__(teaching=teaching, scholar_year=scholar_year)
        self.is_teacher = is_teacher
        self.is_educator = is_educator
        self.column_map = column_map
        if not column_index:
            self.column_to_index = {
                j: i
                for i, j in enumerate(["matricule", "last_name", "first_name", "classe", "tenure"])
            }
        else:
            self.column_to_index = column_index

    def sync(self, text: TextIO, ignore_first_line: bool = False, has_header: bool = False) -> None:
        # First detect dialect.
        dialect = csv.Sniffer().sniff(text.readline())
        # Return to start.
        text.seek(0)

        reader = csv.reader(text, dialect)
        if ignore_first_line:
            next(reader, None)
        # Map column to row index with first line.
        if has_header:
            header = next(reader, None)
            if self.column_map:
                self.column_to_index = {self.column_map[j]: i for i, j in enumerate(header)}
            else:
                self.column_to_index = {j: i for i, j in enumerate(header)}

        super()._sync(reader)

    def get_value(self, entry: list, column: str) -> Union[int, str, date, None]:
        if column == "courses":
            course = {
                "short_name": entry[self.column_to_index["course_name_short"]],
            }
            if "course_name_long" in self.column_to_index:
                course["long_name"] = entry[self.column_to_index["course_name_long"]]
            if "group" in self.column_to_index:
                course["group"] = entry[self.column_to_index["group"]]
            else:
                course["group"] = ""
            try:
                course["id"] = CourseModel.objects.get(short_name=course["short_name"]).id
            except ObjectDoesNotExist:
                course["id"] = CourseModel.objects.latest("id").id + 1
            return course
        if column == "is_teacher":
            return self.is_teacher
        if column == "is_educator":
            return self.is_educator
        try:
            return self.format_value(entry[self.column_to_index[column]], column)
        except KeyError:
            return None


class ImportResponsibleFDB(ImportResponsible):
    column_map = {
        "last_name": "surname",
        "first_name": "firstname",
        "classe": "classes",
    }
    is_teacher = False
    is_educator = False

    def __init__(
        self,
        teaching: TeachingModel,
        fdb_server,
        search_login_directory: bool,
        teaching_type: str,
        ldap_unique_attr="matricule",
        classe_format="%C",
        username_attribute=None,
        sync_course=True,
        scholar_year: ScholarYearModel = None,
    ) -> None:
        super().__init__(teaching, scholar_year)
        self.server = fdb_server
        self.teaching_type = teaching_type
        self.search_login_directory = search_login_directory
        self.ldap_unique_attr = ldap_unique_attr
        self.classe_format = classe_format
        self.sync_course = sync_course
        if username_attribute:
            self.username_attribute = username_attribute

    def sync(self) -> None:
        from libreschoolfdb.reader import get_teachers, get_educators

        scholar_year = get_current_scholar_year()
        self.print_log("Collecting teachers from ProEco database…")
        teachers = get_teachers(
            scholar_year.date_start.year,
            self.server,
            self.teaching_type,
            classe_format=self.classe_format,
        )
        self.is_teacher = True
        self.is_educator = False
        self._sync(teachers.items())

        self.print_log("Collecting educators from ProEco database…")
        educators = get_educators(self.server)
        self.is_teacher = False
        self.is_educator = True
        self._sync(educators.items())

    def get_value(self, entry: dict, column: str) -> Union[int, str, date, None]:
        if "proeco" in settings.INSTALLED_APPS:
            from proeco.models import OverwriteDataModel

            try:
                overwrite = OverwriteDataModel.objects.get(
                    people="responsible", uid=entry[0], field=column
                )
                if "," in overwrite.value:
                    return overwrite.value.split(",")
                if overwrite.value == "None":
                    return None
                return overwrite.value
            except ObjectDoesNotExist:
                pass

        if column == "courses":
            return [c for c in entry[1][column] if "classes" in c and len(c["classes"]) > 0]
        if column == "matricule":
            return entry[0]
        if column == "is_teacher":
            return self.is_teacher
        if column == "is_educator":
            return self.is_educator
        elif column == "username" or column == "password":
            return None
        elif column in self.column_map:
            if self.column_map[column] in entry[1]:
                return entry[1][self.column_map[column]]
            else:
                return None
        else:
            if column in entry[1]:
                return self.format_value(entry[1][column], column)
            return None

    def get_responsible(self, entry):
        matricule = int(self.get_value(entry, "matricule"))
        if not matricule:
            return None

        try:
            return ResponsibleModel.objects.get(matricule=matricule)
        except ObjectDoesNotExist:
            # It may happen that responsible has a temporary matricule, search by email instead.
            try:
                email = self.get_value(entry, "email")
                if not email:
                    raise
                resp = ResponsibleModel.objects.get(email=email)
                # Set definitive matricule.
                resp.matricule = matricule
                return resp
            except ObjectDoesNotExist:
                return ResponsibleModel(matricule=matricule)


class ImportStudent(ImportBase):
    """Base class for importing students."""

    additional_columns = [
        "gender",
        "scholar_year",
        "previous_class",
        "orientation",
        "street",
        "postal_code",
        "locality",
        "student_phone",
        "student_mobile",
        "student_email",
        "resp_last_name",
        "resp_first_name",
        "resp_phone",
        "resp_mobile",
        "resp_email",
        "father_last_name",
        "father_first_name",
        "father_job",
        "father_phone",
        "father_mobile",
        "father_email",
        "mother_last_name",
        "mother_first_name",
        "mother_job",
        "mother_phone",
        "mother_mobile",
        "mother_email",
        "doctor",
        "doctor_phone",
        "mutual",
        "medical_information",
        "birth_date",
        "username",
        "password",
    ]

    relatives = [
        "resp",
        "mother",
        "father",
    ]

    relative_fields = [
        "last_name",
        "first_name",
        "job",
    ]

    contact_fields = [
        "phone",
        "mobile",
        "email",
    ]
    scholar_year = None

    ldap_connection = None
    base_dn = None

    def __init__(
        self,
        teaching: TeachingModel,
        scholar_year: ScholarYearModel = None,
        search_login_directory: bool = False,
    ) -> None:
        super().__init__(teaching, scholar_year)
        self.search_login_directory = search_login_directory

    def format_value(self, value: Union[int, str], column: str) -> Union[int, str, date, None]:
        if type(value) == str and len(value) == 0:
            return None
        if column == "year":
            if len(value) == 1:
                return int(value)
            if len(value) > 1:
                if value[0].isdigit():
                    return int(value[0])
                # Try second character.
                else:
                    return int(value[1])
        if column == "classe_letter":
            return value.lower()
        if column == "birth_date":
            if type(value) == int:
                # Ignore dummy values
                if value == 19000000 or value < 19900000:
                    return date.today()
                return date(
                    year=int(str(value)[:4]), month=int(str(value)[4:6]), day=int(str(value)[6:])
                )
            elif type(value) == str:
                if "-" in value:
                    return value
                if "/" in value:
                    return date(
                        year=int(str(value)[6:11]), month=int(value[3:5]), day=int(value[:2])
                    )

        return value

    def _sync(self, iterable) -> None:
        if not self.teaching:
            self.print_log("teaching is missing, aborting.")
            return
        processed = 0
        student_synced = set()
        if self.search_login_directory:
            self.ldap_connection = get_ldap_connection()
            self.base_dn = settings.AUTH_LDAP_USER_SEARCH.base_dn
        self.print_log("Importing students…(%s)" % self.teaching.display_name)
        for entry in iterable:
            # First check mandatory field.
            matricule = int(self.get_value(entry, "matricule"))
            if not matricule:
                self.print_log("No matricule found, skipping student.")
                continue

            first_name = self.get_value(entry, "first_name")
            if not first_name:
                self.print_log("No first name found, skipping student.")
                continue
            last_name = self.get_value(entry, "last_name")
            if not last_name:
                self.print_log("No last name found, skipping student.")
                continue
            year = self.get_value(entry, "year")
            if not year:
                self.print_log("No year found, skipping student (%s %s)." % (last_name, first_name))
                continue
            classe_letter = self.get_value(entry, "classe_letter")
            if not classe_letter:
                self.print_log(
                    "No classe letter found, skipping student (%s %s)." % (last_name, first_name)
                )
                continue
            try:
                student = StudentModel.objects.get(matricule=matricule)
                student.inactive_from = None
            except ObjectDoesNotExist:
                student = StudentModel(matricule=matricule)

            student.first_name = first_name
            student.last_name = last_name
            student.teaching = self.teaching

            # Check if student's classe already exists.
            try:
                classe = ClasseModel.objects.get(
                    year=year, letter=classe_letter, teaching=self.teaching
                )
            except ObjectDoesNotExist:
                classe = ClasseModel(year=year, letter=classe_letter, teaching=self.teaching)
                classe.save()

            student.save()
            # Check if StudentLevelModel already exists.
            student_level = student.current_student_level
            if not student_level:
                now = timezone.now().date()
                start = now if now > self.scholar_year.date_start else self.scholar_year.date_start

                # Check if a student level already exist for this year but has been already endend.
                try:
                    student_level = StudentLevelModel.objects.get(
                        student=student, scholar_year=self.scholar_year
                    )
                    student_level.classe = classe
                    student_level.date_end = self.scholar_year.date_end
                    student_level.save()
                except ObjectDoesNotExist:
                    student_level = StudentLevelModel.objects.create(
                        student=student,
                        classe=classe,
                        scholar_year=self.scholar_year,
                        date_start=start,
                        date_end=self.scholar_year.date_end,
                    )

            # Check if student's courses already exists.
            if self.sync_course:
                # Get list of existing courses.
                now = timezone_today()
                # If we import given courses before scholar year date start, set as scholar year date start.
                date_start = (
                    now if self.scholar_year.date_start < now else self.scholar_year.date_start
                )

                existing_courses = StudentLevelCourseModel.objects.filter(
                    student_level=student_level, date_start__lte=now, date_end__gte=now
                ).values_list("id", flat=True)
                actual_courses = []

                courses = self.get_value(entry, "courses")
                if courses and type(courses) != list:
                    courses = [courses]
                if courses:
                    for c in courses:
                        try:
                            course_model = CourseModel.objects.get(id=c["id"])
                            course_model.short_name = c["short_name"]
                            course_model.long_name = c["long_name"] if "long_name" in c else ""
                            course_model.save()
                        except ObjectDoesNotExist:
                            course_model = CourseModel(
                                id=c["id"],
                                short_name=c["short_name"],
                                long_name=c["long_name"] if "long_name" in c else "",
                                teaching=self.teaching,
                            )
                            course_model.save()
                        try:
                            given_course = GivenCourseModel.objects.get(
                                course=course_model,
                                group=c["group"],
                                scholar_year=self.scholar_year,
                            )
                        except ObjectDoesNotExist:
                            given_course = GivenCourseModel(
                                course=course_model,
                                group=c["group"],
                                scholar_year=self.scholar_year,
                            )
                            given_course.save()

                        try:
                            # Check if it already exists. If yes, do nothing.
                            student_level_course = StudentLevelCourseModel.objects.get(
                                student_level=student_level,
                                course=given_course,
                            )
                        except ObjectDoesNotExist:
                            student_level_course = StudentLevelCourseModel.objects.create(
                                student_level=student_level,
                                course=given_course,
                                date_start=date_start,
                                date_end=self.scholar_year.date_end,
                            )
                        actual_courses.append(student_level_course.pk)

                    # Set an end date for former given courses in the present scholar year
                    for e_c in existing_courses:
                        if e_c not in actual_courses:
                            s_l_c = StudentLevelCourseModel.objects.get(id=e_c)
                            s_l_c.date_end = now
                            s_l_c.save()

            student.save()

            student_synced.add(student.matricule)

            # Print progress.
            processed += 1
            if processed % 50 == 0:
                self.print_log(processed)

            # Additional info.
            try:
                info = student.additionalstudentinfo
            except ObjectDoesNotExist:
                info = AdditionalStudentInfo(student=student)
            for c in self.additional_columns:
                val = self.get_value(entry, c)
                if val:
                    setattr(info, c, val)
                else:
                    if c == "birth_date":
                        continue
                    setattr(info, c, "")
            if self.search_login_directory:
                self.ldap_connection.search(
                    self.base_dn, "(matricule=%i)" % matricule, attributes="*"
                )
                for r in self.ldap_connection.response:
                    ldap_info = get_django_dict_from_ldap(r)
                    info.username = ldap_info["username"]
                    info.password = ldap_info["password"]
            info.save()

            # Student contact
            # if student.contact:
            #     contact = student.contact
            #     for f in self.contact_fields:
            #         val = self.get_value(entry, f"student_{f}")
            #         if val:
            #             setattr(contact, f, val)
            # else:
            #     contact_info = {
            #         f: self.get_value(entry, f"student_{f}")
            #         for f in self.contact_fields
            #         if self.get_value(entry, f"student_{f}")
            #     }
            #     if contact_info:
            #         contact = ContactModel.objects.create(**contact_info)
            #         student.contact = contact
            #         student.save()

            # Relatives
            # First check if relatives already exist.
            resp_email: str | None = self.get_value(entry, "resp_email")
            resp_last_name: str | None = self.get_value(entry, "resp_last_name")
            resp_first_name: str | None = self.get_value(entry, "resp_first_name")

            relatives = StudentRelativeModel.objects.filter(students=student)
            if relatives.exists():
                # Update data.
                mother_last_name = self.get_value(entry, "mother_last_name")
                mother_first_name = self.get_value(entry, "mother_first_name")

                if mother_last_name:
                    try:
                        mother = relatives.get(relationship=StudentRelativeModel.MOTHER)
                        for f in self.relative_fields:
                            val = self.get_value(entry, f"mother_{f}")
                            if val:
                                setattr(mother, f, val)
                        mother.save()

                        contact = mother.contact
                        if contact:
                            contact_data = {
                                f: self.get_value(entry, f"mother_{f}") for f in self.contact_fields
                            }

                            # Check if there is still info.
                            if any([val for key, val in contact_data.items()]):
                                for key, val in contact_data.items():
                                    val = val if val else ""
                                    setattr(contact, f, val)
                                contact.save()

                                if contact.email == resp_email:
                                    mother.is_legal_responsible = True
                                    mother.save()
                    except MultipleObjectsReturned:
                        print(
                            "Multiple mothers found",
                            student,
                            relatives.filter(relationship=StudentRelativeModel.MOTHER),
                        )
                    except ObjectDoesNotExist:
                        # Create mother.

                        mother_rel_data = {
                            f: self.get_value(entry, f"mother_{f}")
                            for f in self.relative_fields
                            if self.get_value(entry, f"mother_{f}")
                        }
                        mother = StudentRelativeModel(**mother_rel_data)
                        mother.relationship = StudentRelativeModel.MOTHER
                        mother.gender = GENDER_FEMALE

                        if unidecode(f"{mother_last_name} {mother_first_name}") == unidecode(
                            f"{resp_last_name} {resp_first_name}"
                        ):
                            mother.is_legal_responsible = True
                            has_responsible = True

                        mother_contact_data = {
                            f: self.get_value(entry, f"mother_{f}")
                            for f in self.contact_fields
                            if self.get_value(entry, f"mother_{f}")
                        }
                        if mother_contact_data:
                            contact = ContactModel.objects.create(**mother_contact_data)
                            mother.contact = contact

                            # Also check resp email.
                            if contact.email == resp_email:
                                mother.is_legal_responsible = True
                                has_responsible = True

                        mother.save()
                        mother.students.add(student)

                father_last_name = self.get_value(entry, "father_last_name")
                father_first_name = self.get_value(entry, "father_first_name")
                if father_last_name:
                    try:
                        father = relatives.get(relationship=StudentRelativeModel.FATHER)
                        for f in self.relative_fields:
                            val = self.get_value(entry, f"father_{f}")
                            if val:
                                setattr(father, f, val)
                        father.save()

                        contact = father.contact
                        if contact:
                            contact_data = {
                                f: self.get_value(entry, f"father_{f}") for f in self.contact_fields
                            }

                            # Check if there is still info.
                            if any([val for key, val in contact_data.items()]):
                                for key, val in contact_data.items():
                                    val = val if val else ""
                                    setattr(contact, f, val)
                                contact.save()

                                if contact.email == resp_email:
                                    father.is_legal_responsible = True
                                    father.save()
                            else:
                                contact.delete()
                    except MultipleObjectsReturned:
                        print(
                            "Multiple fathers found",
                            student,
                            relatives.filter(relationship=StudentRelativeModel.MOTHER),
                        )
                    except ObjectDoesNotExist:
                        if father_last_name:
                            father_rel_data = {
                                f: self.get_value(entry, f"father_{f}")
                                for f in self.relative_fields
                                if self.get_value(entry, f"father_{f}")
                            }
                            father = StudentRelativeModel(**father_rel_data)
                            father.relationship = StudentRelativeModel.FATHER
                            father.gender = GENDER_MALE

                            if unidecode(father_last_name) == unidecode(
                                resp_last_name
                            ) and unidecode(father_first_name) == unidecode(resp_first_name):
                                father.is_legal_responsible = True
                                has_responsible = True

                            father_contact_data = {
                                f: self.get_value(entry, f"father_{f}")
                                for f in self.contact_fields
                                if self.get_value(entry, f"father_{f}")
                            }

                            if father_contact_data:
                                contact = ContactModel.objects.create(**father_contact_data)
                                father.contact = contact

                                # Also check resp email.
                                if contact.email == resp_email:
                                    father.is_legal_responsible = True
                                    has_responsible = True

                            father.save()
                            father.students.add(student)
            else:
                # Create or set relationship with relative.
                # Check relative by email.
                emails = [
                    self.get_value(entry, f"{r}_email")
                    for r in self.relatives
                    if self.get_value(entry, f"{r}_email")
                ]

                contacts = ContactModel.objects.filter(email__in=emails)
                if contacts.exists():
                    for c in contacts:
                        try:
                            rel = StudentRelativeModel.objects.get(contact=c)
                            rel.students.add(student)
                        except ObjectDoesNotExist:
                            continue
                else:
                    has_responsible = False

                    mother_last_name = self.get_value(entry, "mother_last_name")
                    mother_first_name = self.get_value(entry, "mother_first_name")
                    if mother_last_name:
                        mother_rel_data = {
                            f: self.get_value(entry, f"mother_{f}")
                            for f in self.relative_fields
                            if self.get_value(entry, f"mother_{f}")
                        }
                        mother = StudentRelativeModel(**mother_rel_data)
                        mother.relationship = StudentRelativeModel.MOTHER
                        mother.gender = GENDER_FEMALE

                        if unidecode(f"{mother_last_name} {mother_first_name}") == unidecode(
                            f"{resp_last_name} {resp_first_name}"
                        ):
                            mother.is_legal_responsible = True
                            has_responsible = True

                        mother_contact_data = {
                            f: self.get_value(entry, f"mother_{f}")
                            for f in self.contact_fields
                            if self.get_value(entry, f"mother_{f}")
                        }
                        if mother_contact_data:
                            contact = ContactModel.objects.create(**mother_contact_data)
                            mother.contact = contact

                            # Also check resp email.
                            if contact.email == resp_email:
                                mother.is_legal_responsible = True
                                has_responsible = True

                        mother.save()
                        mother.students.add(student)

                    father_last_name = self.get_value(entry, "father_last_name")
                    father_first_name = self.get_value(entry, "father_first_name")

                    if father_last_name:
                        father_rel_data = {
                            f: self.get_value(entry, f"father_{f}")
                            for f in self.relative_fields
                            if self.get_value(entry, f"father_{f}")
                        }
                        father = StudentRelativeModel(**father_rel_data)
                        father.relationship = StudentRelativeModel.FATHER
                        father.gender = GENDER_MALE

                        if unidecode(father_last_name) == unidecode(resp_last_name) and unidecode(
                            father_first_name
                        ) == unidecode(resp_first_name):
                            father.is_legal_responsible = True
                            has_responsible = True

                        father_contact_data = {
                            f: self.get_value(entry, f"father_{f}")
                            for f in self.contact_fields
                            if self.get_value(entry, f"father_{f}")
                        }

                        if father_contact_data:
                            contact = ContactModel.objects.create(**father_contact_data)
                            father.contact = contact

                            # Also check resp email.
                            if contact.email == resp_email:
                                father.is_legal_responsible = True
                                has_responsible = True

                        father.save()
                        father.students.add(student)

                    # Check if responsible is not the father/mother
                    if not has_responsible:
                        resp_fields = [
                            "last_name",
                            "first_name",
                        ]

                        resp_rel_data = {
                            f: self.get_value(entry, f"resp_{f}")
                            for f in resp_fields
                            if self.get_value(entry, f"resp_{f}")
                        }
                        resp = StudentRelativeModel(**resp_rel_data)
                        resp.relationship = StudentRelativeModel.OTHER
                        resp.is_legal_responsible = True

                        resp_contact_data = {
                            f: self.get_value(entry, f"resp_{f}")
                            for f in self.contact_fields
                            if self.get_value(entry, f"resp_{f}")
                        }
                        if resp_contact_data:
                            contact = ContactModel.objects.create(**resp_contact_data)
                            resp.contact = contact

                        resp.save()
                        resp.students.add(student)

        # Set inactives.
        self.print_log("Set inactive students…")
        all_students = StudentModel.objects.filter(teaching=self.teaching)
        for s in all_students:
            if s.matricule not in student_synced:
                s.inactive_from = timezone.make_aware(timezone.datetime.now())

                # Set end date to student level and student level course models.
                current_student_level = s.current_student_level
                if current_student_level:
                    the_end = timezone.now().date()
                    current_student_level.date_end = the_end
                    current_student_level.save()

                    for s_l_c in StudentLevelCourseModel.objects.filter(
                        student_level=current_student_level
                    ):
                        s_l_c.date_end = the_end
                        s_l_c.save()

                s.save()

        self.print_log("Import done.")


class ImportStudentCSV(ImportStudent):
    def __init__(
        self,
        teaching: TeachingModel,
        scholar_year: ScholarYearModel = None,
        column_map: dict = None,
        column_index: dict = None,
    ) -> None:
        super().__init__(teaching=teaching, scholar_year=scholar_year, search_login_directory=False)
        self.column_map = column_map
        if not column_index:
            self.column_to_index = {
                j: i
                for i, j in enumerate(
                    ["matricule", "last_name", "first_name", "year", "classe_letter"]
                )
            }
        else:
            self.column_to_index = column_index

    def sync(self, text: TextIO, ignore_first_line: bool = False, has_header: bool = False) -> None:
        # First detect dialect.
        dialect = csv.Sniffer().sniff(text.readline())
        # Return to start.
        text.seek(0)

        reader = csv.reader(text, dialect)
        if ignore_first_line:
            next(reader, None)
        # Map column to row index with first line.
        if has_header:
            header = next(reader, None)
            if self.column_map:
                self.column_to_index = {self.column_map[j]: i for i, j in enumerate(header)}
            else:
                self.column_to_index = {j: i for i, j in enumerate(header)}

        super()._sync(reader)

    def get_value(self, entry: list, column: str) -> Union[int, str, date, None]:
        if column == "courses" and "course_name_short" in self.column_to_index:
            course = {
                "short_name": entry[self.column_to_index["course_name_short"]],
            }
            if "course_name_long" in self.column_to_index:
                course["long_name"] = entry[self.column_to_index["course_name_long"]]
            if "group" in self.column_to_index:
                course["group"] = entry[self.column_to_index["group"]]
            else:
                course["group"] = ""
            try:
                course["id"] = CourseModel.objects.get(short_name=course["short_name"]).id
            except ObjectDoesNotExist:
                course["id"] = CourseModel.objects.latest("id").id + 1
            return course
        try:
            return self.format_value(entry[self.column_to_index[column]], column)
        except KeyError:
            return None


class ImportStudentLDAP(ImportStudent):
    def __init__(self, teaching: TeachingModel, scholar_year: ScholarYearModel = None) -> None:
        super().__init__(teaching=teaching, scholar_year=scholar_year, search_login_directory=False)
        self.connection = get_ldap_connection()
        self.base_dn = settings.AUTH_LDAP_USER_SEARCH.base_dn

    def sync(self):
        self.connection.search(
            self.base_dn,
            "(&(objectClass=eleve)(enseignement=%s))" % self.teaching.name,
            attributes="*",
        )
        ldap_entries = map(lambda entry: get_django_dict_from_ldap(entry), self.connection.response)
        super()._sync(ldap_entries)

    def get_value(self, entry: dict, column: str) -> Union[int, str, date, None]:
        if column == "password":
            if "{SHA512}" in entry[column]:
                return "Les données sensibles ne sont disponibles que sur https://local.isln.be"
        return super().get_value(entry, column)


class ImportStudentFDB(ImportStudent):
    column_map = {
        "last_name": "surname",
        "first_name": "firstname",
        "year": "classe_year",
        "doctor": "medecin",
        "doctor_phone": "medecin_phone",
        "mutual": "mutuelle",
        "medical_information": "medical_info",
        "street": "address",
        "locality": "city",
        "student_mobile": "student_gsm",
        "resp_last_name": "resp_surname",
        "resp_first_name": "resp_firstname",
        "resp_phone": "phone",
        "resp_mobile": "gsm",
        "resp_email": "email",
        "father_last_name": "father_surname",
        "father_first_name": "father_firstname",
        "father_mobile": "father_gsm",
        "mother_last_name": "mother_surname",
        "mother_first_name": "mother_firstname",
        "mother_mobile": "mother_gsm",
    }
    overwrites = {
        "students": {},
        "columns": {},
    }

    def __init__(
        self,
        teaching: TeachingModel,
        fdb_server,
        search_login_directory,
        teaching_type,
        classe_format="%C",
        sync_course=True,
        scholar_year: ScholarYearModel = None,
    ) -> None:
        super().__init__(teaching, scholar_year, search_login_directory)
        self.server = fdb_server
        self.teaching_type = teaching_type
        self.classe_format = classe_format
        self.sync_course = sync_course

        if "proeco" in settings.INSTALLED_APPS:
            from proeco.models import OverwriteDataModel

            students_overwrite = OverwriteDataModel.objects.filter(
                people="student",
                uid__isnull=False,
            )
            self.overwrites["students"] = {
                f"{s.uid}-{s.field}": s.value for s in students_overwrite
            }

            columns_overwrite = OverwriteDataModel.objects.filter(
                people="student",
                uid=None,
            )
            self.overwrites["columns"] = {
                f"{c.field}|{c.old_value}": c.value for c in columns_overwrite
            }

    def sync(self):
        from libreschoolfdb.reader import get_students

        self.print_log("Collecting students informations from ProEco database.")
        students = get_students(
            year=self.scholar_year.date_start.year,
            fdb_server=self.server,
            teaching=self.teaching_type,
            absences_info=False,
            classe_format=self.classe_format,
        )
        # print(students)
        student_list = sorted(students.items(), key=lambda x: x[0])
        super()._sync(student_list)

    def get_value(self, entry: dict, column: str) -> Union[int, str, date, None]:
        if "proeco" in settings.INSTALLED_APPS:
            if f"{entry[0]}-{column}" in self.overwrites["students"]:
                return self.overwrites["students"][f"{entry[0]}-{column}"]
            if column in entry[1] and f"{column}|{entry[1][column]}" in self.overwrites["columns"]:
                return self.overwrites["columns"][f"{column}|{entry[1][column]}"]

        if column == "matricule":
            return entry[0]
        elif column == "previous_class":
            if "previous_classe" in entry:
                return entry["previous_classe"]
            else:
                return None
        elif column == "username" or column == "password":
            return None
        elif column == "scholar_year":
            return self.scholar_year.date_start.year
        elif column == "medical_information":
            medical_information = entry[1][self.column_map["medical_information"]]
            if "last_medical_visit" in entry[1]:
                medical_information += (
                    f" - Dernier vaccin tétanos : {entry[1]['last_medical_visit']}"
                )
            return medical_information
        elif column in self.column_map:
            return entry[1][self.column_map[column]]
        else:
            return self.format_value(entry[1][column], column)


class SyncCourses(ImportBase):
    ignore_first_iteration = True

    def is_student_in_group(self, student: StudentModel, group: "str") -> bool:
        pass

    def _sync(self, iterable):
        teachers_synced = set()
        students_synced = set()

        for entry in iterable:
            if self.ignore_first_iteration:
                self.ignore_first_iteration = False
                continue

            if entry[-1] == "0":
                continue

            course = self.get_value(entry, "course")
            teachers = self.get_value(entry, "teachers")
            classes = self.get_value(entry, "classes")

            if not course or not teachers or not classes:
                if course.givencoursemodel_set.all().count() == 0:
                    course.delete()
                continue

            # print(f"course: {course}")
            # print(f"teachers: {teachers}")
            # print(f"classes: {classes}")

            # Build a string like 'classe1.compact_str GRX/classe2.compact_str GRY/...'
            group = "/".join(
                [" ".join((c[0].compact_str, f"GR{c[1]}" if c[1] else "")) for c in classes]
            )
            given_course = GivenCourseModel.objects.get_or_create(course=course, group=group)[0]

            # Add courses and classes to teachers.
            for t in teachers:
                if t.id not in teachers_synced:
                    t.classe.remove(*t.classe.filter(teaching=self.teaching))
                    t.courses.remove(*t.courses.filter(course__teaching=self.teaching))
                    teachers_synced.add(t.id)
                t.courses.add(given_course)
                for c in classes:
                    t.classe.add(c[0])

            # Add courses for students
            for c in classes:
                students = c[0].studentmodel_set.all()
                if c[1]:
                    students = [s for s in students if self.is_student_in_group(s, c[1])]
                for s in students:
                    if s.matricule not in students_synced:
                        s.courses.remove(*s.courses.filter(course__teaching=self.teaching))
                        students_synced.add(s.matricule)
                    s.courses.add(given_course)


class EDTTextSyncCourses(SyncCourses):
    def __init__(
        self,
        teaching: TeachingModel,
        scholar_year: ScholarYearModel = None,
        path_to_group_file: str = None,
    ):
        super.__init__(teaching, scholar_year)

        with open(path_to_group_file, "r") as csvfile:
            self.student_group_relation = {int(r[0]): r[1] for r in list(csv.reader(csvfile))}

    def sync(self, iterable) -> None:
        self._sync(iterable)

    def is_student_in_group(self, student: StudentModel, group: int) -> bool:
        if student.matricule not in self.student_group_relation:
            return False
        return self.student_group_relation[student.matricule] == str(group)

    def get_value(self, entry: object, column: str) -> Union[int, str, date, None]:
        if column == "course":
            long_name = entry[4]
            short_name = entry[3]
            return CourseModel.objects.get_or_create(
                long_name=long_name, short_name=short_name, teaching=self.teaching
            )[0]

        if column == "classes":
            if not entry[7]:
                return None
            # Check if it has group.
            has_group = "<" in entry[7]
            classes_text = [
                c for c in entry[7].split(",") if c and (c[0].isnumeric() or c[1].isnumeric())
            ]
            classes = []
            for c in classes_text:
                c = re.sub(r"(?<=\<).*(?=\>)", "", c).replace("<>", "")
                year_index = next((i for i, e in enumerate(c) if e.isnumeric()))
                year = c[year_index]
                full_classe = c[year_index:].split(" ")
                # has_group = full_classe[-1].upper()[:2] == "GR" and full_classe[-1][-1].isnumeric()
                if has_group:
                    letter = " ".join(full_classe[1:-1]).upper()
                    group = int(full_classe[-1][-1])
                else:
                    letter = " ".join(full_classe[1:]).upper()
                    group = None
                try:
                    classe = ClasseModel.objects.get(
                        teaching=self.teaching, year=year, letter__unaccent__icontains=letter
                    )
                    classes.append((classe, group))
                except ObjectDoesNotExist:
                    print(f"Classe {c} not found")
                    pass

            return classes

        if column == "teachers":
            if not entry[5]:
                return None

            teachers = []
            for teacher_text in entry[5].split(";"):
                first_name_start = (
                    teacher_text.split(" ")[-1][:-1] if teacher_text[-1] == "." else None
                )
                last_name = (
                    " ".join(teacher_text.split(" ")[:-1]) if first_name_start else teacher_text
                )
                teacher = ResponsibleModel.objects.filter(last_name__unaccent__iexact=last_name)
                if first_name_start:
                    teacher = teacher.filter(first_name__unaccent__istartswith=first_name_start)

                if teacher.count() != 1:
                    print(
                        f"Error while searching teacher, teacher found is {teacher.count()} ({last_name})"
                    )
                    return None

                teachers.append(teacher.first())
            return teachers
