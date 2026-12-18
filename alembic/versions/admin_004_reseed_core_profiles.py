"""Seed the missing core global profiles and give all built-in profiles English names.

- Adds the contract, lawsuit and power of attorney profiles (with rules) when no global profile
  of that name or id exists, and enables one only when its document type has no enabled global
  profile yet.
- Renames the seven built-in global profiles, their descriptions, rule names and rule messages to
  English. Updates go by id only, so profiles created by users are never touched.

Downgrade removes the three seeded profiles and does not restore the Polish texts.
"""

import json
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "admin_004_reseed_core_profiles"
down_revision: str | None = "anonymization001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

DESCRIPTION = (
    "Checks that the basic data and sections are present. "
    "It is not a legal assessment and does not verify the authenticity of the document."
)

U = "11111111-1111-4111-8111-1111111111"
L = "22222222-2222-4222-8222-2222222222"
P = "33333333-3333-4333-8333-3333333333"
A = "44444444-4444-4444-8444-4444444444"
INV = "55555555-5555-4555-8555-5555555555"
T = "66666666-6666-4666-8666-6666666666"
D = "77777777-7777-4777-8777-7777777777"

# Profiles that may be missing: id, name, document type,
# rules (id, name, field_name, message, order, severity)
SEEDED = [
    (
        U + "11",
        "Basic check - contract",
        "contract",
        [
            (
                U + "01",
                "Document date",
                "has_date",
                "The date of the contract was not found.",
                10,
                "error",
            ),
            (
                U + "02",
                "Parties",
                "has_parties_section",
                "The section identifying the parties was not found.",
                20,
                "error",
            ),
            (
                U + "03",
                "Subject of the contract",
                "has_subject_section",
                "The section describing the subject of the contract was not found.",
                30,
                "error",
            ),
            (
                U + "04",
                "Signature",
                "has_signature",
                "No signature or signature placeholder was found.",
                40,
                "error",
            ),
            (
                U + "05",
                "Attachments",
                "has_attachments_section",
                "No attachments section was found. Check manually whether it is required.",
                50,
                "warning",
            ),
        ],
    ),
    (
        L + "22",
        "Basic check - lawsuit",
        "lawsuit",
        [
            (
                L + "01",
                "Document date",
                "has_date",
                "The date of the lawsuit was not found.",
                10,
                "error",
            ),
            (
                L + "02",
                "Court",
                "has_court_section",
                "The court designation was not found.",
                20,
                "error",
            ),
            (
                L + "03",
                "Parties",
                "has_parties_section",
                "The designation of the parties was not found.",
                30,
                "error",
            ),
            (
                L + "04",
                "Claim",
                "has_claim_section",
                "The claim or the value of the dispute was not found.",
                40,
                "error",
            ),
            (
                L + "05",
                "Justification",
                "has_justification_section",
                "The justification section was not found.",
                50,
                "error",
            ),
            (
                L + "06",
                "Signature",
                "has_signature",
                "No signature or signature placeholder was found.",
                60,
                "error",
            ),
            (
                L + "07",
                "Attachments",
                "has_attachments_section",
                "No attachments section was found. Check manually whether it is required.",
                70,
                "warning",
            ),
        ],
    ),
    (
        P + "33",
        "Basic check - power of attorney",
        "power_of_attorney",
        [
            (
                P + "01",
                "Document date",
                "has_date",
                "The date of the power of attorney was not found.",
                10,
                "error",
            ),
            (
                P + "02",
                "Principal",
                "has_principal_section",
                "The principal's details were not found.",
                20,
                "error",
            ),
            (
                P + "03",
                "Attorney",
                "has_attorney_section",
                "The attorney's details were not found.",
                30,
                "error",
            ),
            (
                P + "04",
                "Scope of authorization",
                "has_authorization_scope_section",
                "The scope of the authorization was not found.",
                40,
                "error",
            ),
            (
                P + "05",
                "Signature",
                "has_signature",
                "No signature or signature placeholder of the principal was found.",
                50,
                "error",
            ),
        ],
    ),
]

# Profiles that already exist and only get English texts: id, name, rules (id, name, message)
RENAMED = [
    (
        A + "44",
        "Basic check - job application or CV",
        [
            (A + "01", "Candidate name", "The candidate's name was not found."),
            (A + "02", "Contact details", "The contact details were not found."),
            (
                A + "03",
                "Professional experience",
                "The professional experience section was not found.",
            ),
            (A + "04", "Education", "The education section was not found."),
            (A + "05", "Skills", "The skills section was not found."),
            (A + "06", "Data processing consent", "The data processing consent was not found."),
        ],
    ),
    (
        INV + "55",
        "Basic check - invoice",
        [
            (INV + "01", "Invoice number", "The invoice number was not found."),
            (INV + "02", "Issue date", "The issue date was not found."),
            (INV + "03", "Seller", "The seller was not found."),
            (INV + "04", "Buyer", "The buyer was not found."),
            (INV + "05", "Goods or services", "The goods or services were not found."),
            (INV + "06", "Amount due", "The amount due was not found."),
            (INV + "07", "Tax settlement", "The tax settlement was not found."),
        ],
    ),
    (
        T + "66",
        "Basic check - patent document",
        [
            (T + "01", "Title of the invention", "The title of the invention was not found."),
            (
                T + "02",
                "Applicant or rights holder",
                "The applicant or rights holder was not found.",
            ),
            (
                T + "03",
                "Description of the invention",
                "The description of the invention was not found.",
            ),
            (T + "04", "Patent claims", "The patent claims were not found."),
            (T + "05", "Abstract", "The abstract was not found."),
            (
                T + "06",
                "Application or publication number",
                "The application or publication number was not found.",
            ),
        ],
    ),
    (
        D + "77",
        "Basic check - pre-trial demand letter",
        [
            (D + "01", "Creditor", "The creditor was not found."),
            (D + "02", "Debtor", "The debtor was not found."),
            (D + "03", "Amount due", "The amount due was not found."),
            (D + "04", "Payment deadline", "The payment deadline was not found."),
            (D + "05", "Demand date", "The date of the demand was not found."),
            (
                D + "06",
                "Signature of the creditor or attorney",
                "The signature of the creditor or attorney was not found.",
            ),
            (D + "07", "Basis of the claim", "The basis of the claim was not found."),
        ],
    ),
]

# Older databases may hold the Polish "MVP" versions of the seeded profiles under the same ids.
LEGACY_RENAMES = [
    (profile_id, name, [(rule[0], rule[1], rule[3]) for rule in rules])
    for profile_id, name, _type, rules in SEEDED
]


def _seed(connection: sa.Connection) -> None:
    for profile_id, name, document_type, rules in SEEDED:
        inserted = connection.execute(
            sa.text(
                """
                INSERT INTO validation_profiles
                    (id, name, owner_id, revision, description, document_type,
                     is_active, blocked_by_admin)
                SELECT CAST(:id AS uuid), CAST(:name AS varchar), NULL, 1,
                       CAST(:description AS text),
                       CAST(:document_type AS varchar),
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
                "id": profile_id,
                "name": name,
                "description": DESCRIPTION,
                "document_type": document_type,
            },
        ).first()
        if inserted is None:
            continue
        for rule_id, rule_name, field_name, message, order, severity in rules:
            connection.execute(
                sa.text(
                    """
                    INSERT INTO validation_rules
                        (id, profile_id, name, description, rule_type, field_name, rule_config,
                         severity, is_active, "order")
                    VALUES
                        (CAST(:id AS uuid), CAST(:profile_id AS uuid), :name, NULL,
                         'required_field',
                         :field_name, CAST(:config AS jsonb), :severity, true, :order)
                    """
                ),
                {
                    "id": rule_id,
                    "profile_id": profile_id,
                    "name": rule_name,
                    "field_name": field_name,
                    "config": json.dumps({"message": message}, ensure_ascii=False),
                    "severity": severity,
                    "order": order,
                },
            )


def _rename(connection: sa.Connection, profiles: list) -> None:
    for profile_id, name, rules in profiles:
        # A name already used by another global profile must not break the unique index.
        connection.execute(
            sa.text(
                """
                UPDATE validation_profiles SET name = :name, description = :description
                WHERE id = CAST(:id AS uuid) AND owner_id IS NULL
                  AND NOT EXISTS (
                      SELECT 1 FROM validation_profiles other
                      WHERE other.owner_id IS NULL AND other.name = :name
                        AND other.id <> CAST(:id AS uuid)
                  )
                """
            ),
            {"id": profile_id, "name": name, "description": DESCRIPTION},
        )
        for rule_id, rule_name, message in rules:
            connection.execute(
                sa.text(
                    """
                    UPDATE validation_rules
                    SET name = :name,
                        rule_config = jsonb_set(
                            coalesce(rule_config, '{}'::jsonb),
                            '{message}',
                            to_jsonb(CAST(:message AS text))
                        )
                    WHERE id = CAST(:id AS uuid)
                    """
                ),
                {"id": rule_id, "name": rule_name, "message": message},
            )


def upgrade() -> None:
    connection = op.get_bind()
    _seed(connection)
    _rename(connection, LEGACY_RENAMES)
    _rename(connection, RENAMED)


def downgrade() -> None:
    ids = [profile[0] for profile in SEEDED]
    op.execute(
        sa.text("DELETE FROM validation_profiles WHERE id = ANY(CAST(:ids AS uuid[]))").bindparams(
            ids=ids
        )
    )
