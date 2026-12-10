"""FastFrame Admin - Django-like admin interface for FastFrame.

Provides an automatic admin interface for CRUD operations on your models.
Inspired by Django Admin, served as a REST API + bundled React UI.

Example:
    from fastframe.admin import ModelAdmin, admin_site
    from myapp.models import Post

    class PostAdmin(ModelAdmin):
        list_display = ["title", "author", "created_at"]
        search_fields = ["title", "content"]
        list_filter = ["status", "category"]

    admin_site.register(Post, PostAdmin)
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from fastframe.models import Model


class ModelAdmin:
    """Configuration for a model's admin interface.

    Define list views, forms, search, filters, and permissions for a model.
    """

    # Display configuration
    list_display: list[str] = []  # Fields to show in list view
    list_display_links: list[str] | None = None  # Clickable fields (defaults to first)
    list_filter: list[str] = []  # Fields to filter by (list page controls + list API query params)
    #: Extra fields clients may filter on through the list API, without a
    #: control on the list page (e.g. the audit log's ``object_id``). Only
    #: names in ``list_filter`` or here are accepted as filters.
    filter_fields: list[str] = []
    search_fields: list[str] = []  # Fields to search in
    ordering: list[str] | None = None  # Default ordering (uses model Meta if None)

    # Pagination
    list_per_page: int = 25  # Items per page
    list_max_show_all: int = 200  # Max items for "show all" link

    # Performance
    list_select_related: list[str] | None = None  # Auto-detect if None
    prefetch_related: list[str] = []  # M2M and reverse FKs to prefetch

    # Form configuration
    fields: list[str] | None = None  # Fields to show in form (all if None)
    exclude: list[str] = []  # Fields to exclude from form
    readonly_fields: list[str] = []  # Read-only fields

    # Detail view
    fieldsets: list[tuple[str | None, dict[str, Any]]] | None = None  # Grouped fields
    #: Field shown as the record's title. ``None`` uses the model's ``__str__``,
    #: then a recognizable text field, then the primary key.
    record_title: str | None = None

    # Actions
    actions: list[str] = []  # Bulk actions
    actions_on_top: bool = True
    actions_on_bottom: bool = False

    # Permissions
    #
    # These four stay static booleans by default (same for every user) —
    # exactly the pre-v0.4 behavior, so existing ModelAdmin subclasses don't
    # change behavior. Set `enforce_permissions = True` below to switch this
    # model to per-user, per-request checks against permission strings like
    # "blog.change_post" (own + group permissions — see
    # fastframe.contrib.auth.permissions) instead. When enforced, a value
    # of False here still acts as a hard "nobody, ever" override — it's
    # checked first, before any permission-string lookup.
    has_add_permission: bool = True
    has_change_permission: bool = True
    has_delete_permission: bool = True
    has_view_permission: bool = True

    #: Opt-in per model. See the permissions block above.
    enforce_permissions: bool = False

    #: When False, the model stays registered and reachable by URL, and is
    #: left out of the sidebar.
    show_in_navigation: bool = True

    #: Sidebar section. ``None`` groups the model under its app label.
    #: ``"Admin"`` pins it to the Admin section at the foot of the menu
    #: (users, roles, activity).
    nav_group: str | None = None

    # Safety features
    confirmation_required: list[str] = ["delete"]  # Actions requiring confirmation
    save_as: bool = False  # "Save as new" button
    save_on_top: bool = False  # Save buttons on top

    def __init__(self, model: type[Model], admin_site: AdminSite) -> None:
        """Initialize the ModelAdmin.

        Args:
            model: The model class this admin is for.
            admin_site: The AdminSite instance registering this admin.
        """
        self.model = model
        self.admin_site = admin_site
        if self.fields is not None and self.exclude:
            raise ValueError(f"{type(self).__name__} sets both fields and exclude. Use one of them.")

        # Auto-detect select_related if not specified
        if self.list_select_related is None:
            self.list_select_related = self._auto_detect_select_related()

    def _auto_detect_select_related(self) -> list[str]:
        """Auto-detect ForeignKey fields to select_related.

        Every ForeignKey on the model is serialized for the list response
        (``serialize_instance(..., include_relations=True)`` in
        ``fastframe.admin.serializers`` looks up the related object's label
        for *every* FK, not just ones named in ``list_display``), so every
        FK relationship is selected here — not just the ones shown as
        columns.

        Only ``ForeignKey`` (many-to-one, one related object per row)
        qualifies. ``ManyToManyField`` is a collection relationship —
        ``select_related``'s SQL JOIN would duplicate rows and breaks
        under ``LIMIT``/``OFFSET`` pagination; that one needs
        ``prefetch_related`` instead, which this does not auto-apply.

        Returns:
            List of relationship attribute names (e.g. ``"author"`` for an
            ``author_id`` ForeignKey column).
        """
        if not hasattr(self.model, "_meta"):
            return []

        from fastframe.models.fields import ForeignKey

        select_related = []
        for field in self.model._meta.get("fields", {}).values():
            if isinstance(field, ForeignKey):
                rel_name = getattr(field, "relationship_name", None)
                if rel_name:
                    select_related.append(rel_name)

        return select_related

    def get_list_filter(self) -> list[str]:
        """``list_filter`` without write-only fields: the list page's controls."""
        allowed = set(self.get_filter_fields())
        return [name for name in self.list_filter if name in allowed]

    def get_filter_fields(self) -> list[str]:
        """Field names a client may filter the list endpoint on.

        ``list_filter`` plus ``filter_fields``, limited to real, non-secret
        fields: write-only fields (``password``) are never filterable, since
        a filter on them is an oracle for their value.
        """
        model_fields = self.model._meta.get("fields", {})
        allowed: list[str] = []
        for name in [*self.list_filter, *self.filter_fields]:
            field = model_fields.get(name)
            if field is None or getattr(field, "write_only", False) or name in allowed:
                continue
            allowed.append(name)
        return allowed

    def get_list_display(self) -> list[str]:
        """Get fields to display in list view.

        Returns:
            List of field names, or ["__str__"] if not configured.
        """
        return self.list_display or ["__str__"]

    def get_queryset(self, request: Any = None) -> Any:
        """Get the queryset for the list view.

        Override to filter querysets based on request/permissions.

        Args:
            request: The current HTTP request (FastAPI request).

        Returns:
            QuerySet for the model.
        """
        qs = self.model.objects.all()

        # Apply select_related for performance (every FK is touched during
        # list serialization regardless of list_display — see
        # _auto_detect_select_related).
        if self.list_select_related:
            qs = qs.select_related(*self.list_select_related)

        # Ordering is intentionally not applied here. The list route
        # (fastframe.admin.api.list_records) calls get_ordering() itself,
        # only when the request has no explicit sortField — adding it here
        # too would make it a second, lower-priority ORDER BY key behind an
        # explicit column sort, since SQLAlchemy's order_by() is additive.

        return qs

    def get_ordering(self) -> list[str]:
        """Get the ordering for the queryset.

        Returns:
            List of field names for ordering.
        """
        if self.ordering:
            return self.ordering
        # Use model's Meta ordering
        return self.model._meta.get("ordering", [])

    def get_search_results(self, queryset: Any, search_term: str) -> Any:
        """Filter queryset by search term.

        Args:
            queryset: The base queryset.
            search_term: The search string.

        Returns:
            Filtered queryset.
        """
        if not search_term or not self.search_fields:
            return queryset

        # Build Q object for OR search across search_fields
        from fastframe.models import Q

        q_objects = []
        for field in self.search_fields:
            # Use icontains for case-insensitive partial match
            q_objects.append(Q(**{f"{field}__icontains": search_term}))

        # Combine with OR
        if q_objects:
            combined_q = q_objects[0]
            for q in q_objects[1:]:
                combined_q = combined_q | q
            queryset = queryset.filter(combined_q)

        return queryset

    # ------------------------------------------------------------------
    # Permission resolution
    # ------------------------------------------------------------------

    def get_has_view_permission(self, user: Any = None) -> bool:
        """Resolve view permission for ``user`` (a request-scoped snapshot)."""
        return self._resolve_permission("view", self.has_view_permission, user)

    def get_has_add_permission(self, user: Any = None) -> bool:
        """Resolve add permission for ``user`` (a request-scoped snapshot)."""
        return self._resolve_permission("add", self.has_add_permission, user)

    def get_has_change_permission(self, user: Any = None) -> bool:
        """Resolve change permission for ``user`` (a request-scoped snapshot)."""
        return self._resolve_permission("change", self.has_change_permission, user)

    def get_has_delete_permission(self, user: Any = None) -> bool:
        """Resolve delete permission for ``user`` (a request-scoped snapshot)."""
        return self._resolve_permission("delete", self.has_delete_permission, user)

    def permissions_enforced(self) -> bool:
        """Whether per-user permission strings decide access to this model.

        Always true for the auth models (the active user model and
        ``Group``), whatever ``enforce_permissions`` says: who may create,
        edit, or delete accounts must never default to "anyone who can log
        in". Grant ``auth.change_user`` etc. or make the user a superuser.
        """
        return self.enforce_permissions or is_auth_model(self.model)

    def _resolve_permission(self, action: str, static_value: bool, user: Any) -> bool:
        if not self.permissions_enforced():
            return static_value
        if not static_value:
            return False  # hard override: always denied, regardless of permission strings
        from fastframe.contrib.auth.permissions import user_has_model_perm

        return user_has_model_perm(user, self.model, action)

    def get_editable_fields(self, cleaned: dict[str, Any], *, partial: bool) -> dict[str, Any]:
        """Drop keys from ``cleaned`` that this admin's ``fields``/``exclude``/
        ``readonly_fields`` config says shouldn't be writable.

        Applied on both create and update, for both the admin API and the
        generic REST API (they share this ``ModelAdmin`` config).
        """
        allowed = set(self.fields) if self.fields is not None else None
        blocked = set(self.exclude) | set(self.readonly_fields)

        # Auto PK is never writable on create either way (handled upstream
        # in deserialize_payload); nothing extra to do for that here.
        return {
            key: value for key, value in cleaned.items() if (allowed is None or key in allowed) and key not in blocked
        }


_AUTH_MODEL_MODULES = ("fastframe.contrib.auth.models", "fastframe.contrib.auth.access")


def is_auth_model(model: type) -> bool:
    """True for models that control who can log in or what they can do.

    That is the built-in ``User``/``Group`` (and ``UserAccess``), plus the
    project's active ``AUTH_USER_MODEL`` when it is a custom model.
    """
    if getattr(model, "__module__", "") in _AUTH_MODEL_MODULES:
        return True
    try:
        from fastframe.contrib.auth import get_user_model

        return model is get_user_model()
    except Exception:  # noqa: BLE001 - misconfigured AUTH_USER_MODEL: not an auth model
        return False


class AdminSite:
    """The admin site - a registry of models and their admin classes.

    Usage:
        admin_site = AdminSite(name="admin")
        admin_site.register(MyModel, MyModelAdmin)
    """

    def __init__(self, name: str = "admin") -> None:
        """Initialize the admin site.

        Args:
            name: The name/URL prefix for this admin site.
        """
        self.name = name
        self._registry: dict[type[Model], ModelAdmin] = {}

    def register(
        self,
        model: type[Model],
        admin_class: type[ModelAdmin] | None = None,
    ) -> None:
        """Register a model with the admin site.

        Args:
            model: The model class to register.
            admin_class: Optional ModelAdmin subclass. Uses ModelAdmin if None.

        Raises:
            ValueError: If the model is already registered.
        """
        if model in self._registry:
            raise ValueError(f"Model {model.__name__} is already registered")

        # Use default ModelAdmin if none provided
        if admin_class is None:
            admin_class = ModelAdmin

        # Instantiate the admin class
        admin_instance = admin_class(model=model, admin_site=self)
        self._registry[model] = admin_instance

    def unregister(self, model: type[Model]) -> None:
        """Unregister a model from the admin site.

        Args:
            model: The model class to unregister.

        Raises:
            ValueError: If the model is not registered.
        """
        if model not in self._registry:
            raise ValueError(f"Model {model.__name__} is not registered")

        del self._registry[model]

    def is_registered(self, model: type[Model]) -> bool:
        """Check if a model is registered.

        Args:
            model: The model class to check.

        Returns:
            True if registered, False otherwise.
        """
        return model in self._registry

    def get_model_admin(self, model: type[Model]) -> ModelAdmin:
        """Get the ModelAdmin for a model.

        Args:
            model: The model class.

        Returns:
            The ModelAdmin instance.

        Raises:
            KeyError: If the model is not registered.
        """
        return self._registry[model]

    def get_registry(self) -> dict[type[Model], ModelAdmin]:
        """Get the full registry of models.

        Returns:
            Dictionary mapping model classes to ModelAdmin instances.
        """
        return self._registry.copy()


# Global admin site instance
admin_site = AdminSite()


__all__ = ["ModelAdmin", "AdminSite", "admin_site", "is_auth_model"]
