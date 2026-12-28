"""Alembic migration-chain integrity tests."""

from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory

from ekumidayomi.audit.model import AuditRecord
from ekumidayomi.auth.challenge_model import EmailChallenge, PasswordCredential
from ekumidayomi.auth.model import AuthSession, ExternalIdentity
from ekumidayomi.catalogue.model import Category
from ekumidayomi.db.base import Base
from ekumidayomi.jobs.models import Job
from ekumidayomi.outbox.model import OutboxMessage, WorkerControl
from ekumidayomi.users.address import Address
from ekumidayomi.users.model import User

PROJECT_ROOT = Path(__file__).resolve().parents[5]
ALEMBIC_CONFIG = PROJECT_ROOT / "alembic.ini"
EXPECTED_HEAD = "015"


def get_script_directory() -> ScriptDirectory:
    """Load the repository's Alembic revision directory."""
    return ScriptDirectory.from_config(Config(ALEMBIC_CONFIG))


def test_migration_chain_has_exactly_one_platform_head() -> None:
    """Verify the migration history has the expected baseline and a single head."""
    script = get_script_directory()

    assert script.get_heads() == [EXPECTED_HEAD]
    assert script.get_base() == "0001_sprint0_baseline"


def test_platform_schema_revisions_form_one_linear_chain() -> None:
    """Verify each platform revision follows its expected predecessor."""
    baseline = get_script_directory().get_revision("0001_sprint0_baseline")
    outbox = get_script_directory().get_revision("1118b82ffb5c")
    jobs = get_script_directory().get_revision("734dfb7a6638")
    audit = get_script_directory().get_revision("46ad9a9488c3")
    users = get_script_directory().get_revision("4f2722ba18ca")
    sessions = get_script_directory().get_revision("111bac782bb3")
    auth_delivery = get_script_directory().get_revision("d6de65ed565c")
    customer_addresses = get_script_directory().get_revision("caf9c5f2d5ab")
    external_identities = get_script_directory().get_revision("6f324ef7deca")
    categories = get_script_directory().get_revision("60237eda9373")
    products = get_script_directory().get_revision("f78445e50354")
    collections = get_script_directory().get_revision("012")
    variants = get_script_directory().get_revision("013")
    discovery = get_script_directory().get_revision("014")

    assert baseline is not None
    assert baseline.down_revision is None
    assert outbox is not None
    assert outbox.down_revision == "0001_sprint0_baseline"
    assert jobs is not None
    assert jobs.down_revision == "1118b82ffb5c"
    assert audit is not None
    assert audit.down_revision == "734dfb7a6638"
    assert users is not None
    assert users.down_revision == "46ad9a9488c3"
    assert sessions is not None
    assert sessions.down_revision == "4f2722ba18ca"
    assert auth_delivery is not None
    assert auth_delivery.down_revision == "111bac782bb3"
    assert customer_addresses is not None
    assert customer_addresses.down_revision == "d6de65ed565c"
    assert external_identities is not None
    assert external_identities.down_revision == "caf9c5f2d5ab"
    assert categories is not None
    assert categories.down_revision == external_identities.revision
    assert products is not None
    assert products.down_revision == categories.revision
    assert collections is not None
    assert collections.down_revision == products.revision
    assert variants is not None
    assert variants.down_revision == collections.revision
    assert discovery is not None
    assert discovery.down_revision == variants.revision
    state = get_script_directory().get_revision(EXPECTED_HEAD)
    assert state is not None and state.down_revision == discovery.revision


def test_migration_filenames_follow_revision_order() -> None:
    """Keep filename prefixes sequential from the baseline to the current head."""
    revisions = list(get_script_directory().walk_revisions(head="head"))
    for number, revision in enumerate(reversed(revisions), start=1):
        prefix = f"{number:03d}"
        assert Path(revision.path).name.startswith(f"{prefix}_")
        if number >= 12:
            assert revision.revision == prefix


def test_platform_models_are_registered_for_autogeneration() -> None:
    """Check the expected head and the complete set of tables in the shared metadata."""
    script = get_script_directory()

    assert script.get_current_head() == EXPECTED_HEAD
    assert Job.__tablename__ == "jobs"
    assert OutboxMessage.__tablename__ == "outbox_messages"
    assert AuditRecord.__tablename__ == "audit_records"
    assert User.__tablename__ == "users"
    assert AuthSession.__tablename__ == "auth_sessions"
    assert ExternalIdentity.__tablename__ == "external_identities"
    assert EmailChallenge.__tablename__ == "email_challenges"
    assert PasswordCredential.__tablename__ == "password_credentials"
    assert WorkerControl.__tablename__ == "outbox_worker_controls"
    assert Address.__tablename__ == "user_addresses"
    assert Category.__tablename__ == "catalogue_categories"
    assert set(Base.metadata.tables) == {
        "audit_records",
        "auth_sessions",
        "catalogue_cache_state",
        "catalogue_categories",
        "catalogue_collection_products",
        "catalogue_collections",
        "catalogue_product_categories",
        "catalogue_product_slug_aliases",
        "catalogue_product_tags",
        "catalogue_products",
        "catalogue_product_options",
        "catalogue_product_option_values",
        "catalogue_product_variants",
        "catalogue_variant_option_values",
        "catalogue_tags",
        "email_challenges",
        "external_identities",
        "jobs",
        "outbox_messages",
        "outbox_worker_controls",
        "password_credentials",
        "user_addresses",
        "users",
    }
