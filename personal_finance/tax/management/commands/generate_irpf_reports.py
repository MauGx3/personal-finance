"""Generate the Brazilian IRPF export from the command line."""

from datetime import date
from pathlib import Path

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from personal_finance.tax.irpf_export import build_csv_files, build_xlsx
from personal_finance.tax.irpf_rules import SUPPORTED_FILING_YEARS
from personal_finance.tax.irpf_service import IrpfService

User = get_user_model()


class Command(BaseCommand):
    """Generate IRPF workbooks (CSV files + XLSX) for one or all users."""

    help = "Generate the Brazilian IRPF export for a calendar year"

    def add_arguments(self, parser):
        parser.add_argument(
            "--user", type=str, help="Username (all users if omitted)"
        )
        parser.add_argument(
            "--year",
            type=int,
            default=max(SUPPORTED_FILING_YEARS),
            help="Calendar year of the income (default: newest verified)",
        )
        parser.add_argument(
            "--output-dir",
            type=str,
            help="Write files under <dir>/<username>/ (no files if omitted)",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Compute and summarise without saving a report or files",
        )
        parser.add_argument(
            "--no-xlsx", action="store_true", help="Write CSV files only"
        )
        parser.add_argument(
            "--verbose", action="store_true", help="Print warnings too"
        )

    def handle(self, *args, **options):
        year = options["year"]
        if options["user"]:
            users = User.objects.filter(username=options["user"])
            if not users.exists():
                raise CommandError(f"User {options['user']} not found")
        else:
            users = User.objects.filter(is_active=True).order_by("username")

        output_dir = (
            Path(options["output_dir"]) if options["output_dir"] else None
        )
        for user in users:
            try:
                if options["dry_run"]:
                    payload = IrpfService(user).build_payload(year)
                else:
                    payload = self._save_report(user, year)
            except ValueError as exc:
                raise CommandError(str(exc)) from exc
            self._summarise(user, payload, options["verbose"])
            if output_dir and not options["dry_run"]:
                self._write_files(
                    output_dir / user.username, payload, options["no_xlsx"]
                )

    @staticmethod
    def _save_report(user, year: int) -> dict:
        from personal_finance.tax.models import TaxYear
        from personal_finance.tax.report_service import TaxReportService

        tax_year = TaxYear.objects.filter(year=year).first()
        if tax_year is None:
            # TaxYear only keys the stored report here; the IRPF numbers
            # come from irpf_rules, not from these US-oriented fields.
            tax_year = TaxYear.objects.create(
                year=year,
                filing_deadline=date(year + 1, 4, 15),
                standard_deduction_single=0,
                standard_deduction_married=0,
            )
        report = TaxReportService().generate_irpf_report(user, tax_year)
        return report.report_data

    def _summarise(self, user, payload: dict, verbose: bool) -> None:
        totals = payload["totals"]
        self.stdout.write(
            f"{user.username}: {len(payload['bens_e_direitos'])} bens, "
            f"{len(payload['renda_variavel_mensal'])} linhas mensais, "
            f"DARF total R$ {totals['darf_total']}"
        )
        if verbose:
            for warning in payload["meta"]["warnings"]:
                self.stdout.write(self.style.WARNING(f"  {warning}"))

    def _write_files(self, folder: Path, payload: dict, no_xlsx: bool):
        folder.mkdir(parents=True, exist_ok=True)
        today = date.today()
        files = build_csv_files(payload, today)
        if not no_xlsx:
            try:
                year = payload["meta"]["tax_year"]
                files[f"irpf-{year}.xlsx"] = build_xlsx(payload, today)
            except ImportError:
                self.stdout.write(
                    self.style.WARNING("openpyxl not installed; CSV only")
                )
        for name, content in files.items():
            (folder / name).write_bytes(content)
        self.stdout.write(f"  {len(files)} arquivos em {folder}")
