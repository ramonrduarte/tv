from django.db import migrations


def _padronizar(numero):
    # Cópia fixa de financeiro.baixa.padronizar_telefone, para a migração não mudar com o código.
    d = ''.join(c for c in numero or '' if c.isdigit())
    if len(d) in (12, 13) and d.startswith('55'):
        d = d[2:]
    if len(d) == 10 and d[2] in '6789':
        d = d[:2] + '9' + d[2:]
    if len(d) == 11 and d[2] == '9':
        return f'+55 ({d[:2]}) {d[2:7]}-{d[7:]}'
    if len(d) == 10:
        return f'+55 ({d[:2]}) {d[2:6]}-{d[6:]}'
    return (numero or '').strip()


def padronizar(apps, schema_editor):
    for nome in ('Cliente', 'Pagador', 'NumeroPagamento'):
        Modelo = apps.get_model('clientes', nome)
        for obj in Modelo.objects.exclude(whatsapp=''):
            novo = _padronizar(obj.whatsapp)
            if novo != obj.whatsapp:
                Modelo.objects.filter(pk=obj.pk).update(whatsapp=novo)


class Migration(migrations.Migration):
    dependencies = [('clientes', '0005_numero_pagamento')]
    operations = [migrations.RunPython(padronizar, migrations.RunPython.noop)]
