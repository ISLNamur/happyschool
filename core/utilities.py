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

from pathlib import Path
import shutil
import importlib
import datetime

from django.utils import timezone
from django.conf import settings
from django.http import HttpRequest
from django.db.models import ObjectDoesNotExist

from core.models import MenuEntryModel, ScholarYearModel

EXCLUDED_APPS = [
    "daphne",
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.postgres",
    "rest_framework",
    "rest_framework.authtoken",
    "django_filters",
    "channels",
    "crispy_forms",
    "social_django",
    "webpack_loader",
    "proeco",
    "django_cas_ng",
    "debug_toolbar",
    "django_vite_plugin",
    "hijack",
    "hijack.contrib.admin",
    "anymail",
]


def get_current_scholar_year() -> ScholarYearModel:
    """Get the current scholar year. If it does not exist, create it."""
    current_date = timezone.now()
    try:
        scholar_year = ScholarYearModel.objects.get(
            date_start__lte=current_date, date_end__gte=current_date
        )
    except ObjectDoesNotExist:
        # Set the first of August as the start of the scholar year.
        change_date = datetime.date(current_date.year, 8, 1)
        if current_date >= change_date:
            year = current_date.year
        else:
            year = current_date.year - 1

        scholar_year = ScholarYearModel(
            label=f"{year}-{year + 1}",
            date_start=datetime.date(current_date.year, 8, 1),
            date_end=datetime.date(current_date.year + 1, 7, 31),
        )
        scholar_year.save()

    return scholar_year


def get_current_scholar_year_interval() -> tuple:
    """Get the starting and ending date of the current scholar
    year."""
    scholar_year = get_current_scholar_year()

    return (scholar_year.date_start, scholar_year.date_end)


def in_scholar_year(date) -> bool:
    """Determines whether a given date falls within the current
    scholar year."""

    scholar_year = get_current_scholar_year()

    return date >= scholar_year.date_start and date <= scholar_year.date_end


def get_menu(request: HttpRequest, active_app: str = "") -> dict:
    apps = []
    for app in settings.INSTALLED_APPS:
        if app in EXCLUDED_APPS:
            continue
        if app == "core":
            continue
        module = importlib.import_module("%s.views" % app)
        try:
            get_menu_entry = getattr(module, "get_menu_entry")
            menu_entry = get_menu_entry(active_app, request)
            if menu_entry:
                apps.append(menu_entry)
        except AttributeError:
            pass

    for entry in MenuEntryModel.objects.filter(forced_order=None):
        apps.append(
            {
                "app": entry.id,
                "display": entry.display,
                "url": entry.link,
                "active": False,
                "new_tab": True,
            }
        )

    for entry in MenuEntryModel.objects.filter(forced_order__isnull=False):
        apps.insert(
            entry.forced_order,
            {
                "app": entry.id,
                "display": entry.display,
                "url": entry.link,
                "active": False,
                "new_tab": True,
            },
        )

    full_name = request.user.get_full_name() if not request.user.is_anonymous else "anonymous"
    menu = {"full_name": full_name, "apps": apps}
    menu["admin_settings"] = request.user.has_perm("core.add_coresettingsmodel")

    return menu


def check_student_photo(student, copy=True) -> bool:
    photos_dir = Path(settings.BASE_DIR).joinpath("static/photos/")
    student_photo = photos_dir.joinpath(str(student.matricule) + ".jpg")
    if not student_photo.is_file():
        if copy:
            # Copy unknown.jpg to [matricule].jpg
            shutil.copy(str(photos_dir.joinpath("unknown.jpg")), str(student_photo))
        return False
    return True


def extract_day_of_week(day_of_week: str) -> list:
    if not day_of_week:
        return []

    seq_days = day_of_week.strip().split(",")

    # Ensure range or single day are well formatted (!= from x or x-y).
    if [seq for seq in seq_days if len(seq.strip()) != 1 and len(seq.strip()) != 3]:
        raise ValueError

    days = [int(day.strip()) for day in seq_days if len(day.strip()) == 1]
    ranges = [seq.strip() for seq in seq_days if len(seq.strip()) == 3]
    for r in ranges:
        if r[1] != "-":
            raise ValueError
        if int(r[0]) > int(r[2]):
            raise ValueError
        days += list(range(int(r[0]), int(r[2]) + 1))
    days = list(set(days))
    days.sort()
    return days
