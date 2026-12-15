from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


class Company(Base):
    __tablename__ = "companies"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    country_code: Mapped[str | None] = mapped_column(String(2), nullable=True)
    website: Mapped[str | None] = mapped_column(String(500), nullable=True)
    domain: Mapped[str | None] = mapped_column(String(255), nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    contacts: Mapped[list["Contact"]] = relationship(back_populates="company", cascade="all, delete-orphan")
    contact_points: Mapped[list["ContactPoint"]] = relationship(back_populates="company", cascade="all, delete-orphan")
    crawl_jobs: Mapped[list["CrawlJob"]] = relationship(back_populates="company", cascade="all, delete-orphan")
    evidences: Mapped[list["Evidence"]] = relationship(back_populates="company", cascade="all, delete-orphan")

    __table_args__ = (
        UniqueConstraint("domain", name="uq_companies_domain"),
        Index("ix_companies_country_code", "country_code"),
        Index("ix_companies_name", "name"),
    )


class Contact(Base):
    __tablename__ = "contacts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), nullable=False)
    full_name: Mapped[str] = mapped_column(String(255), nullable=False)
    normalized_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    job_title: Mapped[str | None] = mapped_column(String(255), nullable=True)
    department: Mapped[str | None] = mapped_column(String(150), nullable=True)
    profile_url: Mapped[str | None] = mapped_column(String(500), nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    company: Mapped["Company"] = relationship(back_populates="contacts")
    contact_points: Mapped[list["ContactPoint"]] = relationship(back_populates="contact", cascade="all, delete-orphan")
    evidences: Mapped[list["Evidence"]] = relationship(back_populates="contact", passive_deletes=True)

    __table_args__ = (
        UniqueConstraint(
            "company_id", "full_name", "job_title",
            name="uq_contacts_company_name_title",
            postgresql_nulls_not_distinct=True,
        ),
        Index("ix_contacts_company_id", "company_id"),
        Index("ix_contacts_normalized_name", "normalized_name"),
    )


class ContactPoint(Base):
    __tablename__ = "contact_points"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), nullable=False)
    contact_id: Mapped[int | None] = mapped_column(ForeignKey("contacts.id", ondelete="CASCADE"), nullable=True)
    type: Mapped[str] = mapped_column(String(20), nullable=False)
    value: Mapped[str] = mapped_column(String(500), nullable=False)
    normalized_value: Mapped[str] = mapped_column(String(500), nullable=False)
    is_primary: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    verification_status: Mapped[str] = mapped_column(String(30), default="discovered", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    company: Mapped["Company"] = relationship(back_populates="contact_points")
    contact: Mapped["Contact | None"] = relationship(back_populates="contact_points")
    evidences: Mapped[list["Evidence"]] = relationship(back_populates="contact_point", passive_deletes=True)

    __table_args__ = (
        CheckConstraint("type IN ('email', 'phone', 'whatsapp', 'other')", name="ck_contact_points_type"),
        CheckConstraint(
            "verification_status IN ('discovered', 'verified', 'invalid', 'unknown')",
            name="ck_contact_points_verification_status",
        ),
        UniqueConstraint("company_id", "type", "normalized_value", name="uq_contact_points_company_type_value"),
        Index("ix_contact_points_company_id", "company_id"),
        Index("ix_contact_points_contact_id", "contact_id"),
        Index("ix_contact_points_normalized_value", "normalized_value"),
    )


class Evidence(Base):
    __tablename__ = "evidence"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), nullable=False)
    contact_id: Mapped[int | None] = mapped_column(ForeignKey("contacts.id", ondelete="CASCADE"), nullable=True)
    contact_point_id: Mapped[int | None] = mapped_column(ForeignKey("contact_points.id", ondelete="CASCADE"), nullable=True)

    source_url: Mapped[str] = mapped_column(String(1000), nullable=False)
    source_type: Mapped[str] = mapped_column(String(30), nullable=False)
    extraction_method: Mapped[str | None] = mapped_column(String(30), nullable=True)
    raw_value: Mapped[str | None] = mapped_column(Text, nullable=True)
    confidence: Mapped[Decimal | None] = mapped_column(Numeric(4, 3), nullable=True)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    company: Mapped["Company"] = relationship(back_populates="evidences")
    contact: Mapped["Contact | None"] = relationship(back_populates="evidences")
    contact_point: Mapped["ContactPoint | None"] = relationship(back_populates="evidences")

    __table_args__ = (
        CheckConstraint("confidence IS NULL OR (confidence >= 0 AND confidence <= 1)", name="ck_evidence_confidence"),
        Index("ix_evidence_company_id", "company_id"),
        Index("ix_evidence_contact_id", "contact_id"),
        Index("ix_evidence_contact_point_id", "contact_point_id"),
    )


class CrawlJob(Base):
    __tablename__ = "crawl_jobs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), nullable=False)
    target_url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    status: Mapped[str] = mapped_column(String(30), default="pending", nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3, nullable=False)

    scheduled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    company: Mapped["Company"] = relationship(back_populates="crawl_jobs")

    __table_args__ = (
        CheckConstraint("status IN ('pending', 'running', 'completed', 'failed')", name="ck_crawl_jobs_status"),
        CheckConstraint("attempts >= 0 AND max_attempts > 0", name="ck_crawl_jobs_attempts"),
        Index("ix_crawl_jobs_status_scheduled_at", "status", "scheduled_at"),
        Index("ix_crawl_jobs_company_id", "company_id"),
        Index(
            "uq_crawl_jobs_active_company",
            "company_id",
            unique=True,
            postgresql_where=text("status IN ('pending', 'running')"),
        ),
    )
