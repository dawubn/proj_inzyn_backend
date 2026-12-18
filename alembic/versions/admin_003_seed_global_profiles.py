"""Seed the global profiles of invoice, CV/application, patent and demand letter

Revision ID: admin_003_seed_global_profiles
Revises: admin_002_one_active_global
Create Date: 2026-12-14 00:00:02.000000

Until now these four profiles existed only in code (as a fallback when the database had
no profile). The validation now reads global profiles only from the database, so all
seven are there and an administrator can turn each one off. The data is a frozen copy of
the definitions in app/services/mvp_validation_profiles.py as of this revision.

A profile is added only when no global profile of that name exists, and enabled only when
its type has no enabled global profile yet.
"""

import json
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "admin_003_seed_global_profiles"
down_revision: str | None = "admin_002_one_active_global"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

DESCRIPTION = (
    "Kontrola obecności podstawowych danych i treści. "
    "Nie stanowi oceny zgodności z prawem ani autentyczności dokumentu. "
    "Elementy zależne od wariantu dokumentu wymagają osobnego sprawdzenia."
)

# id, name, field_name, message, order, severity
PROFILES = (
    {
        "id": "44444444-4444-4444-8444-444444444444",
        "name": "Kontrola podstawowa - podanie o pracę lub CV",
        "document_type": "application",
        "rules": (
            (
                "44444444-4444-4444-8444-444444444401",
                "Imię i nazwisko kandydata",
                "has_candidate",
                "Nie odnaleziono elementu: imię i nazwisko kandydata.",
                10,
                "error",
            ),
            (
                "44444444-4444-4444-8444-444444444402",
                "Dane kontaktowe",
                "has_contact",
                "Nie odnaleziono elementu: dane kontaktowe.",
                20,
                "error",
            ),
            (
                "44444444-4444-4444-8444-444444444403",
                "Doświadczenie zawodowe",
                "has_experience",
                "Nie odnaleziono elementu: doświadczenie zawodowe.",
                30,
                "error",
            ),
            (
                "44444444-4444-4444-8444-444444444404",
                "Wykształcenie",
                "has_education",
                "Nie odnaleziono elementu: wykształcenie.",
                40,
                "error",
            ),
            (
                "44444444-4444-4444-8444-444444444405",
                "Umiejętności",
                "has_skills",
                "Nie odnaleziono elementu: umiejętności.",
                50,
                "warning",
            ),
            (
                "44444444-4444-4444-8444-444444444406",
                "Zgoda na przetwarzanie danych",
                "has_data_consent",
                "Nie odnaleziono elementu: zgoda na przetwarzanie danych.",
                60,
                "warning",
            ),
        ),
    },
    {
        "id": "55555555-5555-4555-8555-555555555555",
        "name": "Kontrola podstawowa - faktura",
        "document_type": "invoice",
        "rules": (
            (
                "55555555-5555-4555-8555-555555555501",
                "Numer faktury",
                "has_invoice_number",
                "Nie odnaleziono elementu: numer faktury.",
                10,
                "error",
            ),
            (
                "55555555-5555-4555-8555-555555555502",
                "Data wystawienia",
                "has_issue_date",
                "Nie odnaleziono elementu: data wystawienia.",
                20,
                "error",
            ),
            (
                "55555555-5555-4555-8555-555555555503",
                "Sprzedawca",
                "has_seller",
                "Nie odnaleziono elementu: sprzedawca.",
                30,
                "error",
            ),
            (
                "55555555-5555-4555-8555-555555555504",
                "Nabywca",
                "has_buyer",
                "Nie odnaleziono elementu: nabywca.",
                40,
                "error",
            ),
            (
                "55555555-5555-4555-8555-555555555505",
                "Towary lub usługi",
                "has_invoice_items",
                "Nie odnaleziono elementu: towary lub usługi.",
                50,
                "error",
            ),
            (
                "55555555-5555-4555-8555-555555555506",
                "Kwota należności",
                "has_invoice_total",
                "Nie odnaleziono elementu: kwota należności.",
                60,
                "error",
            ),
            (
                "55555555-5555-4555-8555-555555555507",
                "Rozliczenie podatku",
                "has_tax_details",
                "Nie odnaleziono elementu: rozliczenie podatku.",
                70,
                "warning",
            ),
        ),
    },
    {
        "id": "66666666-6666-4666-8666-666666666666",
        "name": "Kontrola podstawowa - dokument patentowy",
        "document_type": "patent",
        "rules": (
            (
                "66666666-6666-4666-8666-666666666601",
                "Tytuł wynalazku",
                "has_invention_title",
                "Nie odnaleziono elementu: tytuł wynalazku.",
                10,
                "error",
            ),
            (
                "66666666-6666-4666-8666-666666666602",
                "Zgłaszający lub uprawniony",
                "has_patent_applicant",
                "Nie odnaleziono elementu: zgłaszający lub uprawniony.",
                20,
                "error",
            ),
            (
                "66666666-6666-4666-8666-666666666603",
                "Opis wynalazku",
                "has_invention_description",
                "Nie odnaleziono elementu: opis wynalazku.",
                30,
                "error",
            ),
            (
                "66666666-6666-4666-8666-666666666604",
                "Zastrzeżenia patentowe",
                "has_patent_claims",
                "Nie odnaleziono elementu: zastrzeżenia patentowe.",
                40,
                "warning",
            ),
            (
                "66666666-6666-4666-8666-666666666605",
                "Skrót opisu",
                "has_patent_abstract",
                "Nie odnaleziono elementu: skrót opisu.",
                50,
                "warning",
            ),
            (
                "66666666-6666-4666-8666-666666666606",
                "Numer zgłoszenia lub publikacji",
                "has_patent_number",
                "Nie odnaleziono elementu: numer zgłoszenia lub publikacji.",
                60,
                "warning",
            ),
        ),
    },
    {
        "id": "77777777-7777-4777-8777-777777777777",
        "name": "Kontrola podstawowa - wezwanie do zapłaty",
        "document_type": "demand_letter",
        "rules": (
            (
                "77777777-7777-4777-8777-777777777701",
                "Wierzyciel",
                "has_creditor",
                "Nie odnaleziono elementu: wierzyciel.",
                10,
                "error",
            ),
            (
                "77777777-7777-4777-8777-777777777702",
                "Dłużnik",
                "has_debtor",
                "Nie odnaleziono elementu: dłużnik.",
                20,
                "error",
            ),
            (
                "77777777-7777-4777-8777-777777777703",
                "Kwota do zapłaty",
                "has_demand_amount",
                "Nie odnaleziono elementu: kwota do zapłaty.",
                30,
                "error",
            ),
            (
                "77777777-7777-4777-8777-777777777704",
                "Termin zapłaty",
                "has_payment_deadline",
                "Nie odnaleziono elementu: termin zapłaty.",
                40,
                "error",
            ),
            (
                "77777777-7777-4777-8777-777777777705",
                "Data wezwania",
                "has_demand_date",
                "Nie odnaleziono elementu: data wezwania.",
                50,
                "error",
            ),
            (
                "77777777-7777-4777-8777-777777777706",
                "Podpis wierzyciela lub pełnomocnika",
                "has_signature",
                "Nie odnaleziono elementu: podpis wierzyciela lub pełnomocnika.",
                60,
                "error",
            ),
            (
                "77777777-7777-4777-8777-777777777707",
                "Podstawa roszczenia",
                "has_demand_basis",
                "Nie odnaleziono elementu: podstawa roszczenia.",
                70,
                "warning",
            ),
        ),
    },
)


def upgrade() -> None:
    connection = op.get_bind()
    for profile in PROFILES:
        inserted = connection.execute(
            sa.text(
                """
                INSERT INTO validation_profiles
                    (id, name, owner_id, revision, description, document_type, is_active,
                     blocked_by_admin)
                SELECT CAST(:id AS uuid), CAST(:name AS varchar), NULL, 1,
                       CAST(:description AS text), CAST(:document_type AS varchar),
                       NOT EXISTS (
                           SELECT 1 FROM validation_profiles
                           WHERE owner_id IS NULL AND is_active
                             AND document_type = CAST(:document_type AS varchar)
                       ),
                       false
                WHERE NOT EXISTS (
                    SELECT 1 FROM validation_profiles
                    WHERE owner_id IS NULL
                      AND (name = CAST(:name AS varchar) OR id = CAST(:id AS uuid))
                )
                RETURNING id
                """
            ),
            {
                "id": profile["id"],
                "name": profile["name"],
                "description": DESCRIPTION,
                "document_type": profile["document_type"],
            },
        ).first()
        if inserted is None:
            continue
        for rule_id, name, field_name, message, order, severity in profile["rules"]:
            connection.execute(
                sa.text(
                    """
                    INSERT INTO validation_rules
                        (id, profile_id, name, description, rule_type, field_name,
                         rule_config, severity, is_active, "order")
                    VALUES
                        (CAST(:id AS uuid), CAST(:profile_id AS uuid), :name, NULL,
                         'required_field', :field_name, CAST(:config AS jsonb), :severity,
                         true, :order)
                    """
                ),
                {
                    "id": rule_id,
                    "profile_id": profile["id"],
                    "name": name,
                    "field_name": field_name,
                    "config": json.dumps({"message": message}, ensure_ascii=False),
                    "severity": severity,
                    "order": order,
                },
            )


def downgrade() -> None:
    ids = [profile["id"] for profile in PROFILES]
    op.execute(
        sa.text("DELETE FROM validation_profiles WHERE id = ANY(CAST(:ids AS uuid[]))").bindparams(
            ids=ids
        )
    )
