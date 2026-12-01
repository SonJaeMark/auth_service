from getpass import getpass

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from auth_service.auth_utils import generate_user_code, hash_password, split_full_name
from auth_service.models import AdminProfile, User


class Command(BaseCommand):
    help = "Create an admin account (admins cannot be created through the API)."

    def add_arguments(self, parser):
        parser.add_argument("--email", required=True)
        parser.add_argument("--full-name", required=True)
        parser.add_argument("--password", help="Omit to be prompted securely")

    def handle(self, *args, **options):
        email = options["email"].strip().lower()
        password = options["password"] or getpass("Password: ")
        if not password:
            raise CommandError("Password is required")
        if User.objects.filter(email=email).exists():
            raise CommandError(f"{email} already exists")

        firstname, lastname = split_full_name(options["full_name"])
        with transaction.atomic():
            user = User.objects.create(
                user_code=generate_user_code(),
                email=email,
                password_hash=hash_password(password),
                full_name=options["full_name"].strip(),
                role=User.Role.ADMIN,
                is_active=True,
            )
            AdminProfile.objects.create(
                user=user, firstname=firstname, lastname=lastname, ntc_email=email
            )
        self.stdout.write(self.style.SUCCESS(f"Admin created: {email}"))