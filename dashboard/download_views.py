from django.http import Http404, HttpResponseRedirect
from django.shortcuts import get_object_or_404
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from .models import WindowsInstaller


@require_safe
@never_cache
def windows_installer_download(request, installer_id):
    installer = get_object_or_404(WindowsInstaller, pk=installer_id)
    if not installer.file:
        raise Http404("Installer not found")
    return HttpResponseRedirect(installer.file.url)
