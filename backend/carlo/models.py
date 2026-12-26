from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Identity,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from .domain import TaskStage, TaskStatus

DEFAULT_MODEL_MAX_TOKENS = 16_384


class Base(DeclarativeBase):
    pass


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class Project(TimestampMixin, Base):
    __tablename__ = "projects"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    key: Mapped[str] = mapped_column(String(12), unique=True)
    repository_path: Mapped[str] = mapped_column(Text, unique=True)
    default_branch: Mapped[str] = mapped_column(String(120), default="main")
    integration_branch: Mapped[str] = mapped_column(String(120), default="carlo-Dev")
    next_task_sequence: Mapped[int] = mapped_column(Integer, default=1)
    policies: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    validation_commands: Mapped[list[str]] = mapped_column(JSONB, default=list)

    tasks: Mapped[list["Task"]] = relationship(
        back_populates="project", cascade="all, delete-orphan", passive_deletes=True
    )
    discoveries: Mapped[list["Discovery"]] = relationship(
        back_populates="project", cascade="all, delete-orphan", passive_deletes=True
    )


class User(TimestampMixin, Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    username: Mapped[str] = mapped_column(String(80), unique=True)
    password_hash: Mapped[str] = mapped_column(Text)
    role: Mapped[str] = mapped_column(String(30), default="member")
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class ProjectMembership(TimestampMixin, Base):
    __tablename__ = "project_memberships"
    __table_args__ = (UniqueConstraint("user_id", "project_id"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    role: Mapped[str] = mapped_column(String(30), default="contributor")


class UserSession(TimestampMixin, Base):
    __tablename__ = "user_sessions"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    token_digest: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    user: Mapped[User] = relationship(lazy="joined")


class PipelineResource(TimestampMixin, Base):
    __tablename__ = "pipeline_resources"
    __table_args__ = (
        Index("uq_pipeline_default", "kind", unique=True, postgresql_where=text("is_default")),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True)
    kind: Mapped[str] = mapped_column(String(24))
    properties: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    ciphertext: Mapped[bytes | None] = mapped_column(LargeBinary)
    nonce: Mapped[bytes | None] = mapped_column(LargeBinary)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False)


class Runner(TimestampMixin, Base):
    __tablename__ = "runners"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    name: Mapped[str] = mapped_column(String(80), unique=True)
    host: Mapped[str] = mapped_column(String(253))
    port: Mapped[int] = mapped_column(Integer, default=22)
    username: Mapped[str] = mapped_column(String(80))
    identity_file: Mapped[str] = mapped_column(Text)
    workspace_root: Mapped[str] = mapped_column(Text, default=".carlo")
    host_key: Mapped[str | None] = mapped_column(Text)
    fingerprint: Mapped[str | None] = mapped_column(String(160))
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    last_check_ok: Mapped[bool | None] = mapped_column(Boolean)
    last_check_error: Mapped[str | None] = mapped_column(Text)
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ActionRun(TimestampMixin, Base):
    __tablename__ = "action_runs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('queued', 'running', 'succeeded', 'failed', "
            "'cancelled', 'interrupted')",
            name="ck_action_runs_status",
        ),
        Index("ix_action_runs_queue", "status", "requested_at", "id"),
        Index("ix_action_runs_project_history", "project_id", "requested_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    requested_by_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), index=True
    )
    action_key: Mapped[str] = mapped_column(String(120))
    action_name: Mapped[str] = mapped_column(String(160))
    definition: Mapped[dict[str, Any]] = mapped_column(JSONB)
    runner_name: Mapped[str] = mapped_column(String(80))
    runner_snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    status: Mapped[str] = mapped_column(String(20), default="queued", index=True)
    internal_stage: Mapped[str] = mapped_column(String(30), default="queued")
    commit_sha: Mapped[str] = mapped_column(String(64))
    branch_name: Mapped[str | None] = mapped_column(String(240))
    origin: Mapped[str | None] = mapped_column(Text)
    env_file: Mapped[str | None] = mapped_column(Text)
    env_names: Mapped[list[str]] = mapped_column(JSONB, default=list)
    requested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancel_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    current_step: Mapped[int | None] = mapped_column(Integer)
    process_group: Mapped[int | None] = mapped_column(BigInteger)
    workspace_path: Mapped[str | None] = mapped_column(Text)
    artifact_path: Mapped[str] = mapped_column(Text)
    secret_path: Mapped[str | None] = mapped_column(Text)
    log_offset: Mapped[int] = mapped_column(BigInteger, default=0)
    recent_output: Mapped[str] = mapped_column(Text, default="")
    exit_code: Mapped[int | None] = mapped_column(Integer)
    error: Mapped[str | None] = mapped_column(Text)
    cleanup_pending: Mapped[bool] = mapped_column(Boolean, default=False)

    steps: Mapped[list["ActionStep"]] = relationship(
        order_by="ActionStep.position",
        cascade="all, delete-orphan",
        passive_deletes=True,
        lazy="selectin",
    )


class ActionStep(TimestampMixin, Base):
    __tablename__ = "action_steps"
    __table_args__ = (
        UniqueConstraint("run_id", "position"),
        CheckConstraint(
            "status IN ('pending', 'running', 'succeeded', 'failed', "
            "'cancelled', 'skipped')",
            name="ck_action_steps_status",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    run_id: Mapped[int] = mapped_column(
        ForeignKey("action_runs.id", ondelete="CASCADE"), index=True
    )
    position: Mapped[int] = mapped_column(Integer)
    command: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), default="pending")
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    exit_code: Mapped[int | None] = mapped_column(Integer)
    log_start: Mapped[int | None] = mapped_column(BigInteger)
    log_end: Mapped[int | None] = mapped_column(BigInteger)


class LoginFailure(Base):
    __tablename__ = "login_failures"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    username: Mapped[str] = mapped_column(String(80), index=True)
    source_ip: Mapped[str] = mapped_column(String(80), index=True)
    attempted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True
    )


class ModelProvider(TimestampMixin, Base):
    __tablename__ = "model_providers"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    slug: Mapped[str] = mapped_column(String(80), unique=True)
    kind: Mapped[str] = mapped_column(String(40), default="openai-compatible")
    base_url: Mapped[str] = mapped_column(Text)
    credential_ciphertext: Mapped[bytes | None] = mapped_column(LargeBinary)
    credential_nonce: Mapped[bytes | None] = mapped_column(LargeBinary)
    credential_key_version: Mapped[int] = mapped_column(Integer, default=1)
    credential_hint: Mapped[str | None] = mapped_column(String(20))
    compatibility: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    refresh_interval_minutes: Mapped[int] = mapped_column(Integer, default=15)
    last_refresh_attempt_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    last_refresh_success_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    last_refresh_status: Mapped[str] = mapped_column(String(20), default="NEVER")
    last_refresh_error: Mapped[str | None] = mapped_column(Text)
    active: Mapped[bool] = mapped_column(Boolean, default=True)

    models: Mapped[list["AvailableModel"]] = relationship(
        back_populates="model_provider",
        foreign_keys="AvailableModel.model_provider_id",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class AvailableModel(TimestampMixin, Base):
    __tablename__ = "available_models"
    __table_args__ = (
        UniqueConstraint("model_provider_id", "external_id"),
        CheckConstraint(
            "status IN ('AVAILABLE', 'UNAVAILABLE')",
            name="ck_available_models_status",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    model_provider_id: Mapped[int] = mapped_column(
        ForeignKey("model_providers.id", ondelete="CASCADE"), index=True
    )
    external_id: Mapped[str] = mapped_column(String(240))
    display_name: Mapped[str | None] = mapped_column(String(240))
    status: Mapped[str] = mapped_column(String(20), default="AVAILABLE", index=True)
    discovered_context_window: Mapped[int | None] = mapped_column(Integer)
    discovered_max_tokens: Mapped[int | None] = mapped_column(Integer)
    context_window_override: Mapped[int | None] = mapped_column(Integer)
    max_tokens_override: Mapped[int | None] = mapped_column(Integer)
    input_modalities: Mapped[list[str]] = mapped_column(JSONB, default=list)
    reasoning: Mapped[bool] = mapped_column(Boolean, default=False)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSONB, default=dict
    )
    first_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    model_provider: Mapped[ModelProvider] = relationship(
        back_populates="models", foreign_keys=[model_provider_id]
    )

    @property
    def effective_context_window(self) -> int | None:
        return self.context_window_override or self.discovered_context_window

    @property
    def effective_max_tokens(self) -> int:
        if self.max_tokens_override or self.discovered_max_tokens:
            return self.max_tokens_override or self.discovered_max_tokens
        context = self.effective_context_window
        return min(DEFAULT_MODEL_MAX_TOKENS, max(1, context // 4)) if context else DEFAULT_MODEL_MAX_TOKENS


class PiRuntimeSettings(TimestampMixin, Base):
    __tablename__ = "pi_runtime_settings"
    __table_args__ = (
        CheckConstraint("id = 1", name="ck_pi_runtime_settings_singleton"),
        CheckConstraint(
            "reserve_percent BETWEEN 1 AND 90",
            name="ck_pi_runtime_settings_reserve_percent",
        ),
        CheckConstraint(
            "keep_recent_percent BETWEEN 1 AND 90",
            name="ck_pi_runtime_settings_keep_recent_percent",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    compaction_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    reserve_percent: Mapped[int] = mapped_column(Integer, default=10)
    keep_recent_percent: Mapped[int] = mapped_column(Integer, default=20)
    default_packages: Mapped[list[str]] = mapped_column(
        JSONB, default=lambda: ["ponytail"]
    )
    default_skills: Mapped[list[str]] = mapped_column(JSONB, default=list)
    standards: Mapped[dict[str, str]] = mapped_column(JSONB, default=dict, server_default="{}")


class PiPackage(TimestampMixin, Base):
    __tablename__ = "pi_packages"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    source: Mapped[str] = mapped_column(Text)
    identity: Mapped[str] = mapped_column(String(255), unique=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    pinned: Mapped[bool] = mapped_column(Boolean, default=False)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False)
    active_version: Mapped[str | None] = mapped_column(String(255))
    active_artifact_path: Mapped[str | None] = mapped_column(Text)
    resources: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    last_update_attempt_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    last_update_success_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    last_update_status: Mapped[str] = mapped_column(String(20), default="NEVER")
    last_update_error: Mapped[str | None] = mapped_column(Text)


class AgentProfilePackage(Base):
    __tablename__ = "agent_profile_packages"

    agent_profile_id: Mapped[int] = mapped_column(
        ForeignKey("agent_profiles.id", ondelete="CASCADE"), primary_key=True
    )
    package_id: Mapped[int] = mapped_column(
        ForeignKey("pi_packages.id", ondelete="CASCADE"), primary_key=True
    )


class AgentProfile(TimestampMixin, Base):
    __tablename__ = "agent_profiles"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    name: Mapped[str] = mapped_column(String(40), unique=True)
    provider: Mapped[str] = mapped_column(String(40), default="pi")
    effort: Mapped[str | None] = mapped_column(String(20))
    permissions: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    default_skills: Mapped[list[str]] = mapped_column(JSONB, default=list)
    default_packages: Mapped[list[str]] = mapped_column(JSONB, default=list)
    context_policy: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    execution_policy: Mapped[dict[str, Any]] = mapped_column(
        JSONB, default=dict, server_default="{}",
    )
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    available_model_id: Mapped[int | None] = mapped_column(
        ForeignKey("available_models.id", ondelete="RESTRICT")
    )


class Task(TimestampMixin, Base):
    __tablename__ = "tasks"
    __table_args__ = (
        UniqueConstraint("project_id", "sequence"),
        Index(
            "uq_tasks_active_parent_position",
            "parent_task_id",
            "subtask_position",
            unique=True,
            postgresql_where=text("superseded_at IS NULL"),
        ),
        CheckConstraint(
            "subtask_position IS NULL OR subtask_position >= 0",
            name="ck_tasks_subtask_position",
        ),
    )

    id: Mapped[str] = mapped_column(String(80), primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    sequence: Mapped[int] = mapped_column(Integer)
    title: Mapped[str] = mapped_column(String(240))
    goal: Mapped[str] = mapped_column(Text)
    prompt_path: Mapped[str | None] = mapped_column(Text)
    status: Mapped[TaskStatus] = mapped_column(
        Enum(TaskStatus, name="task_status"), default=TaskStatus.NOT_READY
    )
    stage: Mapped[TaskStage] = mapped_column(
        Enum(TaskStage, name="task_stage"), default=TaskStage.CREATED
    )
    priority: Mapped[int] = mapped_column(Integer, default=0)
    created_source: Mapped[str] = mapped_column(String(40), default="web")
    version: Mapped[int] = mapped_column(Integer, default=1)
    approved_plan_revision: Mapped[int | None] = mapped_column(Integer)
    branch_name: Mapped[str | None] = mapped_column(String(240))
    worktree_path: Mapped[str | None] = mapped_column(Text)
    checkpoint_sha: Mapped[str | None] = mapped_column(String(64))
    active_profile_id: Mapped[int | None] = mapped_column(
        ForeignKey("agent_profiles.id")
    )
    planning_session_id: Mapped[str | None] = mapped_column(String(160))
    planning_cursor: Mapped[str | None] = mapped_column(String(160))
    planning_question: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    parent_task_id: Mapped[str | None] = mapped_column(
        ForeignKey("tasks.id", ondelete="CASCADE"), index=True
    )
    subtask_position: Mapped[int | None] = mapped_column(Integer)
    superseded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    depends_on_task_ids: Mapped[list[str]] = mapped_column(JSONB, default=list)

    project: Mapped[Project] = relationship(back_populates="tasks", lazy="selectin")
    parent: Mapped["Task | None"] = relationship(
        remote_side="Task.id", back_populates="children"
    )
    children: Mapped[list["Task"]] = relationship(
        back_populates="parent",
        order_by="Task.subtask_position",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    plans: Mapped[list["PlanRevision"]] = relationship(
        back_populates="task", cascade="all, delete-orphan", passive_deletes=True
    )
    events: Mapped[list["Event"]] = relationship(
        back_populates="task", cascade="all, delete-orphan", passive_deletes=True
    )


class Discovery(TimestampMixin, Base):
    __tablename__ = "discoveries"
    __table_args__ = (
        CheckConstraint("status IN ('OPEN', 'CLOSED')", name="ck_discoveries_status"),
        Index("ix_discoveries_project_status_activity", "project_id", "status", "last_active_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    title: Mapped[str] = mapped_column(String(240))
    status: Mapped[str] = mapped_column(String(10), default="OPEN", index=True)
    profile_id: Mapped[int | None] = mapped_column(ForeignKey("agent_profiles.id"))
    task_id: Mapped[str | None] = mapped_column(
        ForeignKey("tasks.id", ondelete="SET NULL"), index=True
    )
    provider_session_id: Mapped[str] = mapped_column(String(160), unique=True)
    session_path: Mapped[str | None] = mapped_column(Text)
    provider_cursor: Mapped[str | None] = mapped_column(String(160))
    state: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    memory_path: Mapped[str] = mapped_column(Text)
    final_summary: Mapped[str | None] = mapped_column(Text)
    last_active_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True
    )
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    project: Mapped[Project] = relationship(back_populates="discoveries", lazy="selectin")
    messages: Mapped[list["DiscoveryMessage"]] = relationship(
        back_populates="discovery",
        order_by="DiscoveryMessage.sequence",
        cascade="all, delete-orphan",
        passive_deletes=True,
        lazy="selectin",
    )
    turns: Mapped[list["DiscoveryTurn"]] = relationship(
        back_populates="discovery",
        order_by="DiscoveryTurn.id",
        cascade="all, delete-orphan",
        passive_deletes=True,
        lazy="selectin",
    )
    events: Mapped[list["Event"]] = relationship(
        back_populates="discovery", cascade="all, delete-orphan", passive_deletes=True
    )


class DiscoveryMessage(Base):
    __tablename__ = "discovery_messages"
    __table_args__ = (
        UniqueConstraint("discovery_id", "sequence"),
        UniqueConstraint("discovery_id", "provider_entry_id"),
        CheckConstraint(
            "role IN ('user', 'assistant', 'tool', 'system')",
            name="ck_discovery_messages_role",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    discovery_id: Mapped[int] = mapped_column(
        ForeignKey("discoveries.id", ondelete="CASCADE"), index=True
    )
    sequence: Mapped[int] = mapped_column(Integer)
    role: Mapped[str] = mapped_column(String(20))
    content: Mapped[str] = mapped_column(Text)
    provider_entry_id: Mapped[str | None] = mapped_column(String(160))
    metadata_json: Mapped[dict[str, Any]] = mapped_column("metadata", JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    discovery: Mapped[Discovery] = relationship(back_populates="messages")
    turn: Mapped["DiscoveryTurn | None"] = relationship(
        back_populates="input_message", uselist=False
    )


class DiscoveryTurn(TimestampMixin, Base):
    __tablename__ = "discovery_turns"
    __table_args__ = (
        CheckConstraint("kind IN ('CHAT', 'CLOSE')", name="ck_discovery_turns_kind"),
        CheckConstraint(
            "status IN ('QUEUED', 'RUNNING', 'COMPLETED', 'INTERRUPTED', 'FAILED')",
            name="ck_discovery_turns_status",
        ),
        Index("ix_discovery_turns_queue", "status", "created_at", "id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    discovery_id: Mapped[int] = mapped_column(
        ForeignKey("discoveries.id", ondelete="CASCADE"), index=True
    )
    input_message_id: Mapped[int] = mapped_column(
        ForeignKey("discovery_messages.id", ondelete="CASCADE"), unique=True
    )
    kind: Mapped[str] = mapped_column(String(10), default="CHAT")
    status: Mapped[str] = mapped_column(String(20), default="QUEUED", index=True)
    provider_request_id: Mapped[str | None] = mapped_column(String(160))
    provider_cursor: Mapped[str | None] = mapped_column(String(160))
    cancel_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[str | None] = mapped_column(Text)

    discovery: Mapped[Discovery] = relationship(back_populates="turns")
    input_message: Mapped[DiscoveryMessage] = relationship(back_populates="turn")


class PlanRevision(TimestampMixin, Base):
    __tablename__ = "plan_revisions"
    __table_args__ = (UniqueConstraint("task_id", "revision"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    task_id: Mapped[str] = mapped_column(
        ForeignKey("tasks.id", ondelete="CASCADE"), index=True
    )
    revision: Mapped[int] = mapped_column(Integer)
    brief_markdown: Mapped[str] = mapped_column(Text)
    plan_markdown: Mapped[str] = mapped_column(Text)
    metadata_json: Mapped[dict[str, Any]] = mapped_column("metadata", JSONB)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    task: Mapped[Task] = relationship(back_populates="plans")


class Attempt(TimestampMixin, Base):
    __tablename__ = "attempts"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    task_id: Mapped[str] = mapped_column(
        ForeignKey("tasks.id", ondelete="CASCADE"), index=True
    )
    number: Mapped[int] = mapped_column(Integer)
    profile_id: Mapped[int | None] = mapped_column(ForeignKey("agent_profiles.id"))
    provider_session_id: Mapped[str | None] = mapped_column(String(160))
    instruction: Mapped[str] = mapped_column(Text)
    outcome: Mapped[str | None] = mapped_column(String(40))
    checkpoint_sha: Mapped[str | None] = mapped_column(String(64))
    diff_hash: Mapped[str | None] = mapped_column(String(64))
    error_fingerprint: Mapped[str | None] = mapped_column(String(64))
    progress: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    artifact_path: Mapped[str | None] = mapped_column(Text)


class ValidationRun(TimestampMixin, Base):
    __tablename__ = "validation_runs"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    task_id: Mapped[str] = mapped_column(
        ForeignKey("tasks.id", ondelete="CASCADE"), index=True
    )
    attempt_id: Mapped[int | None] = mapped_column(
        ForeignKey("attempts.id", ondelete="SET NULL")
    )
    command: Mapped[str] = mapped_column(Text)
    exit_code: Mapped[int | None] = mapped_column(Integer)
    classification: Mapped[str] = mapped_column(String(30))
    summary: Mapped[str] = mapped_column(Text)
    artifact_path: Mapped[str | None] = mapped_column(Text)
    failure_count: Mapped[int | None] = mapped_column(Integer)


class Escalation(TimestampMixin, Base):
    __tablename__ = "escalations"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    task_id: Mapped[str] = mapped_column(
        ForeignKey("tasks.id", ondelete="CASCADE"), index=True
    )
    reason: Mapped[str] = mapped_column(String(80))
    evidence: Mapped[dict[str, Any]] = mapped_column(JSONB)
    diagnosis: Mapped[str | None] = mapped_column(Text)
    strategy: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(30), default="started")


class Event(Base):
    __tablename__ = "events"

    sequence: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    task_id: Mapped[str | None] = mapped_column(
        ForeignKey("tasks.id", ondelete="CASCADE"), index=True
    )
    discovery_id: Mapped[int | None] = mapped_column(
        ForeignKey("discoveries.id", ondelete="CASCADE"), index=True
    )
    type: Mapped[str] = mapped_column(String(100), index=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    task: Mapped[Task | None] = relationship(back_populates="events")
    discovery: Mapped[Discovery | None] = relationship(back_populates="events")


class NotificationCursor(TimestampMixin, Base):
    __tablename__ = "notification_cursors"

    destination: Mapped[str] = mapped_column(String(160), primary_key=True)
    last_sequence: Mapped[int] = mapped_column(BigInteger)


class NotificationDelivery(TimestampMixin, Base):
    __tablename__ = "notification_deliveries"
    __table_args__ = (UniqueConstraint("event_sequence", "destination"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    event_sequence: Mapped[int] = mapped_column(
        ForeignKey("events.sequence", ondelete="CASCADE"), index=True
    )
    destination: Mapped[str] = mapped_column(String(160), index=True)
    status: Mapped[str] = mapped_column(String(20), default="pending")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(Text)
