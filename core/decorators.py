from functools import wraps
 
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
 
 
def role_required(*roles):
    """Allow a view only for users whose role is in `roles`, e.g. @role_required("ADMIN")."""
 
    def decorator(view):
        @wraps(view)
        @login_required
        def wrapper(request, *args, **kwargs):
            if request.user.role not in roles:
                raise PermissionDenied  # Django answers with "403 Forbidden"
            return view(request, *args, **kwargs)
 
        return wrapper
 
    return decorator
