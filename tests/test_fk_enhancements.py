"""ForeignKey: type inference from the target PK, primary_key/unique (one-to-one),
and SQLite foreign-key enforcement (ON DELETE CASCADE / RESTRICT)."""

import pytest
from sqlalchemy import BigInteger, Uuid
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import configure_mappers

from fastframe.models import Model, fields
from fastframe_orm.session import session_scope


class FkUuidParent(Model):
    id = fields.UUIDField(primary_key=True)
    name = fields.CharField(max_length=50)

    class Meta:
        db_table = "fk_uuid_parents"


class FkUuidChild(Model):
    parent_id = fields.ForeignKey(FkUuidParent, on_delete="CASCADE")

    class Meta:
        db_table = "fk_uuid_children"


class FkBigParent(Model):
    id = fields.BigAutoField()

    class Meta:
        db_table = "fk_big_parents"


class FkBigChild(Model):
    parent_id = fields.ForeignKey("FkBigParent")

    class Meta:
        db_table = "fk_big_children"


class FkOwner(Model):
    name = fields.CharField(max_length=50)

    class Meta:
        db_table = "fk_owners"


class FkOwnerProfile(Model):
    """One-to-one table keyed by its parent."""

    owner_id = fields.ForeignKey(FkOwner, primary_key=True, on_delete="CASCADE", related_name="profile")
    bio = fields.CharField(max_length=100, blank=True, default="")

    class Meta:
        db_table = "fk_owner_profiles"


class FkUniqueRef(Model):
    owner_id = fields.ForeignKey(FkOwner, unique=True, on_delete="CASCADE")

    class Meta:
        db_table = "fk_unique_refs"


class FkRestrictChild(Model):
    owner_id = fields.ForeignKey(FkOwner, on_delete="RESTRICT")

    class Meta:
        db_table = "fk_restrict_children"


class FkSetNullChild(Model):
    # null=True is the ForeignKey default, so SET_NULL needs no extra argument.
    owner_id = fields.ForeignKey(FkOwner, on_delete="SET_NULL")

    class Meta:
        db_table = "fk_set_null_children"


@pytest.fixture
def db(miniproject_env):
    from fastframe_orm.engine import get_engine

    configure_mappers()
    Model.metadata.create_all(bind=get_engine())
    yield
    with session_scope():
        for model in (FkOwnerProfile, FkUniqueRef, FkRestrictChild, FkSetNullChild, FkUuidChild, FkOwner, FkUuidParent):
            for obj in list(model.objects.all()):
                obj.delete()


def test_fk_to_uuid_pk_gets_uuid_column():
    configure_mappers()
    assert isinstance(FkUuidChild.__table__.c.parent_id.type, Uuid)


def test_fk_to_string_target_bigint_pk_gets_bigint_column():
    configure_mappers()
    assert isinstance(FkBigChild.__table__.c.parent_id.type, BigInteger)


def test_fk_primary_key_is_the_pk_and_not_nullable():
    configure_mappers()
    col = FkOwnerProfile.__table__.c.owner_id
    assert col.primary_key
    assert not col.nullable
    assert "id" not in FkOwnerProfile.__table__.c
    assert [fk.target_fullname for fk in col.foreign_keys] == ["fk_owners.id"]


def test_fk_unique_creates_unique_column():
    assert FkUniqueRef.__table__.c.owner_id.unique


def test_set_null_needs_no_explicit_null():
    assert FkSetNullChild.__table__.c.owner_id.nullable


def test_one_to_one_reverse_is_scalar(db):
    with session_scope():
        owner = FkOwner(name="ann")
        owner.save()
        FkOwnerProfile(owner_id=owner.id, bio="hi").save()
        assert FkOwner.objects.get(name="ann").profile.bio == "hi"


def test_uuid_fk_round_trip(db):
    with session_scope():
        parent = FkUuidParent(name="p")
        parent.save()
        FkUuidChild(parent_id=parent.id).save()
        assert FkUuidChild.objects.get(parent_id=parent.id).parent.name == "p"


def test_sqlite_enforces_on_delete_cascade(db):
    with session_scope():
        owner = FkOwner(name="cascade")
        owner.save()
        FkUniqueRef(owner_id=owner.id).save()
        owner_id = owner.id
    with session_scope():
        FkOwner.objects.filter(id=owner_id).delete()  # bulk DELETE: DB-level cascade only
    with session_scope():
        assert FkUniqueRef.objects.filter(owner_id=owner_id).count() == 0


def test_sqlite_enforces_on_delete_restrict(db):
    with session_scope():
        owner = FkOwner(name="restrict")
        owner.save()
        FkRestrictChild(owner_id=owner.id).save()
        owner_id = owner.id
    with pytest.raises(IntegrityError), session_scope():
        FkOwner.objects.filter(id=owner_id).delete()
    with session_scope():
        FkRestrictChild.objects.filter(owner_id=owner_id).delete()


def test_sqlite_rejects_dangling_reference(db):
    with pytest.raises(IntegrityError), session_scope():
        FkRestrictChild(owner_id=999_999).save()
