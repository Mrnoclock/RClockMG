from pydantic import BaseModel
from typing import Optional, List, Literal


class PanelPrerequisites(BaseModel):
    rebecca_required: bool
    rebecca_required_before: bool
    source_panel_required: bool
    source_panel_required_before: bool
    install_notes: dict[str, str]  # en, fa, ru


class PanelInfo(BaseModel):
    id: str
    name: dict[str, str]
    icon: str
    support_level: Literal["full", "partial", "experimental", "db_only"]
    subscription_mode: Literal["native", "redirect", "changed"]
    description: dict[str, str]
    warnings: dict[str, List[str]]
    prerequisites: PanelPrerequisites
    supported_source_dbs: List[str]
    enabled: bool = True
    coming_soon: bool = False
    show_in_migrate: bool = True


class MigrationRequest(BaseModel):
    source_panel: str
    source_db: Optional[str] = None
    upload_id: Optional[str] = None
    upload_bundle_id: Optional[str] = None
    install_redirect: bool = True
    # Public address for new links and the target of old ones.
    # Empty → taken from Rebecca's .env / certificate / IP.
    redirect_domain: Optional[str] = None
    redirect_port: Optional[int] = None
    redirect_scheme: Optional[str] = None
    # Optional second hostname for Certbot SAN (panel domain ≠ sub domain).
    panel_domain: Optional[str] = None
    enable_certbot: bool = False


class BackupCleanupRequest(BaseModel):
    upload_id: str
    rule_ids: List[str] = []


class DatabaseSwitchRequest(BaseModel):
    target_db: Literal["sqlite", "mysql", "mariadb"]
    confirmed: bool = False


class RebeccaRestoreRequest(BaseModel):
    upload_id: str
    confirmed: bool = False
    disable_nodes_after_restore: bool = False
    # Operator accepted running without a way back (e.g. no disk space for a copy).
    allow_without_rollback: bool = False


class UnlockRequest(BaseModel):
    password: str
