# Custom user model

`AUTH_USER_MODEL = "accounts.CustomUser"` replaces the built-in `auth.User`.
`get_user_model()` and `createadminuser` follow that setting.

```bash
python manage.py createadminuser --username admin --email admin@example.com --password admin123 --no-input
python -m uvicorn app:app --reload
```

The admin user list includes the extra `phone` field. Privileges live in the
`auth_user_access` table: `accounts/models.py` imports `UserAccess` after
defining `CustomUser`, and `createadminuser` grants admin access there. Grant
it to other accounts with `fastframe.contrib.auth.access.set_access(user,
admin=True)`.
