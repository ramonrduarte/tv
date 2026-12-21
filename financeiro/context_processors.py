def comprovantes(request):
    user = getattr(request, 'user', None)
    if not user or not user.is_authenticated:
        return {}
    from .models import Comprovante
    return {'comprovantes_aguardando': Comprovante.objects.filter(status='aguardando').count()}
