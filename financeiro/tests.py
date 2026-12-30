from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.urls import reverse

from clientes.models import Cliente, Pagador
from listas.models import ListaCanais

from .baixa import mesmo_numero, numero_canonico, planejar_baixa
from .models import Comprovante, Mensalidade

TOKEN = 'token-teste'
HOJE = date.today()


class NumeroTests(TestCase):
    def test_nono_digito_e_ddi(self):
        self.assertEqual(numero_canonico('+55 (11) 98765-4321'), '1187654321')
        self.assertTrue(mesmo_numero('5511987654321', '551187654321'))
        self.assertTrue(mesmo_numero('11987654321', '+55 11 8765-4321'))
        self.assertFalse(mesmo_numero('11987654321', '21987654321'))
        self.assertFalse(mesmo_numero('', '11987654321'))


class Base(TestCase):
    def setUp(self):
        self.cliente = Cliente.objects.create(nome='Raquel', whatsapp='11987654321')
        # Sem data_ativacao na criação para o signal não gerar a primeira mensalidade.
        self.a = ListaCanais.objects.create(
            cliente=self.cliente, nome='Sala', usuario='a', senha='x', valor_mensalidade=Decimal('30'))
        self.b = ListaCanais.objects.create(
            cliente=self.cliente, nome='Quarto', usuario='b', senha='x', valor_mensalidade=Decimal('20'))
        ListaCanais.objects.filter(pk__in=[self.a.pk, self.b.pk]).update(data_ativacao=HOJE - timedelta(days=60))
        self.a.refresh_from_db(); self.b.refresh_from_db()

    def mens(self, lista, dias, valor=None, status='pendente'):
        return Mensalidade.objects.create(
            lista=lista, valor=valor or lista.valor_mensalidade,
            vencimento=HOJE + timedelta(days=dias), status=status)

    def listas(self):
        return ListaCanais.objects.filter(cliente=self.cliente)


class PlanoTests(Base):
    def test_valor_que_nao_cobre_a_mais_antiga_nao_adianta_outra_lista(self):
        # Antes: R$ 20 com A (R$ 30) atrasada pagava um mês adiantado de B.
        self.mens(self.a, -5)
        plano = planejar_baixa(self.listas(), Decimal('20'))
        self.assertEqual(plano.a_pagar, [])
        self.assertEqual(plano.futuras, [])
        self.assertEqual(plano.saldo, Decimal('20'))

    def test_fecha_exato(self):
        self.mens(self.a, -5)
        self.mens(self.b, -3)
        plano = planejar_baixa(self.listas(), Decimal('50'))
        self.assertTrue(plano.fecha_exato)

    def test_sobra_adianta_so_quando_nada_fica_em_aberto(self):
        self.mens(self.a, -5)
        plano = planejar_baixa(self.listas(), Decimal('50'))
        self.assertEqual(len(plano.a_pagar), 1)
        self.assertEqual(len(plano.futuras), 1)
        self.assertFalse(plano.fecha_exato)

    def test_sobra_paga_um_mes_de_cada_lista_antes_de_repetir(self):
        # Pagador com 4 listas de R$ 25, uma atrasada em cada, paga R$ 200:
        # quita as 4 e adianta 1 mês de cada (não 4 meses de uma lista só).
        pagador = Pagador.objects.create(nome='Jose Felipe', whatsapp='51 99999-0000')
        listas = []
        for i, nome in enumerate(['L1', 'L2', 'L3', 'L4']):
            lista = ListaCanais.objects.create(cliente=self.cliente, pagador=pagador, nome=nome, usuario=nome,
                                               senha='x', valor_mensalidade=Decimal('25'))
            ListaCanais.objects.filter(pk=lista.pk).update(data_ativacao=HOJE - timedelta(days=90))
            lista.refresh_from_db()
            self.mens(lista, -60 + i)
            listas.append(lista)
        plano = planejar_baixa(ListaCanais.objects.filter(pagador=pagador), Decimal('200'))
        self.assertEqual(len(plano.a_pagar), 4)
        self.assertEqual(sorted(l.nome for l, _ in plano.futuras), ['L1', 'L2', 'L3', 'L4'])
        self.assertEqual(plano.saldo, Decimal('0'))
        # R$ 225: a quinta vai para a lista de vencimento mais antigo de novo.
        plano = planejar_baixa(ListaCanais.objects.filter(pagador=pagador), Decimal('225'))
        self.assertEqual([l.nome for l, _ in plano.futuras], ['L1', 'L2', 'L3', 'L4', 'L1'])


def comprovante(**extra):
    dados = {
        'whatsapp': '+55 11 8765-4321', 'contato_nome': 'Raquel',
        'conversa_id': '10', 'mensagem_id': '100',
        'anexo_url': 'https://chat.exemplo/arquivo.jpg',
        'arquivo_hash': 'a' * 64,
        'valor': '50.00', 'data_pagamento': HOJE.isoformat(),
        'id_transacao': 'E12345678202612211200abcdef', 'tipo': 'pix',
        'pagador_nome': 'Raquel Souza', 'recebedor_nome': 'Fulano de Tal',
        'recebedor_documento': '***.456.789-**',
        'dados_extraidos': {'eh_comprovante': True},
    }
    dados.update(extra)
    return dados


@override_settings(API_TOKEN_WHATSAPP=TOKEN, COMPROVANTE_RECEBEDORES=['Fulano de Tal'],
                   COMPROVANTE_BAIXA_AUTOMATICA=True, COMPROVANTE_DIAS_MAX=5)
class ComprovanteApiTests(Base):
    url = reverse('api:comprovantes')

    def post(self, dados):
        return self.client.post(self.url, dados, content_type='application/json', HTTP_X_API_TOKEN=TOKEN)

    def test_sem_token(self):
        r = self.client.post(self.url, comprovante(), content_type='application/json')
        self.assertEqual(r.status_code, 403)

    def test_baixa_automatica_quando_tudo_confere(self):
        ma, mb = self.mens(self.a, -5), self.mens(self.b, -3)
        r = self.post(comprovante())
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(r.json()['status'], 'baixado')
        ma.refresh_from_db(); mb.refresh_from_db()
        self.assertEqual((ma.status, mb.status), ('pago', 'pago'))
        self.assertIn('Baixa feita', r.json()['nota'])

    def test_mesmo_comprovante_duas_vezes_nao_baixa_de_novo(self):
        self.mens(self.a, -5); self.mens(self.b, -3)
        self.post(comprovante())
        antes = Mensalidade.objects.filter(status='pago').count()
        # Reenviado em outra mensagem, mesmo E2E e mesmo arquivo
        r = self.post(comprovante(mensagem_id='101'))
        self.assertEqual(r.json()['status'], 'rejeitado')
        self.assertIn('repetido', r.json()['motivo'])
        self.assertEqual(Mensalidade.objects.filter(status='pago').count(), antes)
        # Mesmo arquivo, sem E2E lido
        r = self.post(comprovante(mensagem_id='102', id_transacao=''))
        self.assertEqual(r.json()['status'], 'rejeitado')
        self.assertEqual(Mensalidade.objects.filter(status='pago').count(), antes)

    def test_webhook_repetido_devolve_o_mesmo(self):
        self.mens(self.a, -5); self.mens(self.b, -3)
        r1 = self.post(comprovante())
        r2 = self.post(comprovante())
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r1.json()['id'], r2.json()['id'])
        self.assertEqual(Comprovante.objects.count(), 1)

    def test_recebedor_errado_fica_aguardando(self):
        self.mens(self.a, -5); self.mens(self.b, -3)
        r = self.post(comprovante(recebedor_nome='Outra Pessoa', recebedor_documento=''))
        self.assertEqual(r.json()['status'], 'aguardando')
        self.assertIn('Recebedor diferente', r.json()['motivo'])
        self.assertFalse(Mensalidade.objects.filter(status='pago').exists())

    def test_valor_que_nao_fecha_fica_aguardando(self):
        self.mens(self.a, -5); self.mens(self.b, -3)
        r = self.post(comprovante(valor='40.00'))
        self.assertEqual(r.json()['status'], 'aguardando')
        self.assertIn('Sobra R$ 10', r.json()['motivo'])
        self.assertIn('parcial', r.json()['motivo'])

    def test_valor_exato_da_mais_antiga_baixa_so_ela(self):
        ma, mb = self.mens(self.a, -5), self.mens(self.b, -3)
        r = self.post(comprovante(valor='30.00'))
        self.assertEqual(r.json()['status'], 'baixado')
        ma.refresh_from_db(); mb.refresh_from_db()
        self.assertEqual(ma.status, 'pago')
        self.assertNotEqual(mb.status, 'pago')
        self.assertIn('Continua em aberto', r.json()['nota'])

    def test_data_antiga_ou_futura_fica_aguardando(self):
        self.mens(self.a, -5); self.mens(self.b, -3)
        r = self.post(comprovante(data_pagamento=(HOJE - timedelta(days=10)).isoformat()))
        self.assertEqual(r.json()['status'], 'aguardando')
        r = self.post(comprovante(mensagem_id='200', arquivo_hash='b' * 64, id_transacao='E2',
                                  data_pagamento=(HOJE + timedelta(days=2)).isoformat()))
        self.assertIn('futuro', r.json()['motivo'])

    def test_numero_desconhecido(self):
        r = self.post(comprovante(whatsapp='5521900000000'))
        self.assertEqual(r.json()['status'], 'aguardando')
        self.assertIn('Pagador não encontrado', r.json()['motivo'])

    def test_nao_e_comprovante(self):
        r = self.post(comprovante(dados_extraidos={'eh_comprovante': False}, valor=None))
        self.assertEqual(r.json()['status'], 'rejeitado')

    def test_pagador_separado(self):
        p = Pagador.objects.create(nome='Mãe', whatsapp='21999998888')
        self.a.pagador = p; self.a.save()
        m = self.mens(self.a, -5)
        r = self.post(comprovante(whatsapp='552199998888', valor='30.00'))
        self.assertEqual(r.json()['status'], 'baixado', r.json())
        m.refresh_from_db()
        self.assertEqual(m.status, 'pago')

    @override_settings(COMPROVANTE_BAIXA_AUTOMATICA=False)
    def test_baixa_automatica_desligada(self):
        self.mens(self.a, -5); self.mens(self.b, -3)
        r = self.post(comprovante())
        self.assertEqual(r.json()['status'], 'aguardando')
        self.assertIn('baixa automática desligada', r.json()['motivo'])


@override_settings(API_TOKEN_WHATSAPP=TOKEN, COMPROVANTE_RECEBEDORES=[], COMPROVANTE_BAIXA_AUTOMATICA=True)
class RecebedorNaoConfiguradoTests(Base):
    def test_sem_recebedores_nunca_baixa_sozinho(self):
        self.mens(self.a, -5); self.mens(self.b, -3)
        r = self.client.post(reverse('api:comprovantes'), comprovante(),
                             content_type='application/json', HTTP_X_API_TOKEN=TOKEN)
        self.assertEqual(r.json()['status'], 'aguardando')


@override_settings(API_TOKEN_WHATSAPP=TOKEN, COMPROVANTE_RECEBEDORES=['Fulano de Tal'],
                   COMPROVANTE_BAIXA_AUTOMATICA=False)
class TelaConferenciaTests(Base):
    def setUp(self):
        super().setUp()
        self.user = User.objects.create_user('op', password='x')
        self.client.force_login(self.user)
        self.ma, self.mb = self.mens(self.a, -5), self.mens(self.b, -3)
        r = self.client.post(reverse('api:comprovantes'), comprovante(),
                             content_type='application/json', HTTP_X_API_TOKEN=TOKEN)
        self.c = Comprovante.objects.get(pk=r.json()['id'])

    def test_lista_e_detalhe_abrem(self):
        r = self.client.get(reverse('financeiro:comprovantes'))
        self.assertContains(r, 'Raquel')
        r = self.client.get(reverse('financeiro:comprovante', args=[self.c.pk]))
        self.assertContains(r, 'Dar baixa nas marcadas')
        self.assertEqual(r.context['marcadas'], {self.ma.pk, self.mb.pk})

    def test_aprovar(self):
        r = self.client.post(reverse('financeiro:comprovante', args=[self.c.pk]),
                             {'acao': 'aprovar', 'mensalidades': [self.ma.pk]})
        self.assertEqual(r.status_code, 302)
        self.c.refresh_from_db(); self.ma.refresh_from_db(); self.mb.refresh_from_db()
        self.assertEqual(self.c.status, 'baixado')
        self.assertEqual(self.ma.status, 'pago')
        self.assertEqual(self.ma.data_pagamento, HOJE)
        self.assertNotEqual(self.mb.status, 'pago')
        self.assertEqual(self.c.decidido_por, self.user)

    def test_rejeitar(self):
        self.client.post(reverse('financeiro:comprovante', args=[self.c.pk]),
                         {'acao': 'rejeitar', 'motivo': 'falso'})
        self.c.refresh_from_db()
        self.assertEqual(self.c.status, 'rejeitado')
        self.assertFalse(Mensalidade.objects.filter(status='pago').exists())

    def test_ja_decidido_nao_aceita_nova_acao(self):
        self.client.post(reverse('financeiro:comprovante', args=[self.c.pk]), {'acao': 'rejeitar'})
        self.client.post(reverse('financeiro:comprovante', args=[self.c.pk]),
                         {'acao': 'aprovar', 'mensalidades': [self.ma.pk]})
        self.ma.refresh_from_db()
        self.assertNotEqual(self.ma.status, 'pago')


@override_settings(API_TOKEN_WHATSAPP=TOKEN)
class PagamentoAvulsoTests(Base):
    def test_nao_paga_mes_futuro_com_pendencia_antiga(self):
        ma = self.mens(self.a, -5)
        r = self.client.post(reverse('api:pagamento_avulso'), {'nome': 'Raquel', 'valor': '20.00'},
                             content_type='application/json', HTTP_X_API_TOKEN=TOKEN)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()['mensalidades_pagas'], [])
        self.assertIn('saldo_nao_aplicado', r.json())
        ma.refresh_from_db()
        self.assertEqual(ma.status, 'atrasado')
        self.assertFalse(Mensalidade.objects.filter(status='pago').exists())

    def test_paga_e_adianta_quando_sobra(self):
        self.mens(self.a, -5)
        r = self.client.post(reverse('api:pagamento_avulso'), {'whatsapp': '11987654321', 'valor': '50.00'},
                             content_type='application/json', HTTP_X_API_TOKEN=TOKEN)
        self.assertEqual(len(r.json()['mensalidades_pagas']), 2)


@override_settings(API_TOKEN_WHATSAPP=TOKEN, COMPROVANTE_RECEBEDORES=['Fulano de Tal'],
                   COMPROVANTE_BAIXA_AUTOMATICA=True)
class VinculoPelaTelaTests(Base):
    """Comprovante de número desconhecido: escolher a pessoa na tela e salvar o número."""

    def setUp(self):
        super().setUp()
        from clientes.models import NumeroPagamento  # noqa: F401
        self.user = User.objects.create_user('op', password='x')
        self.client.force_login(self.user)
        self.pagador = Pagador.objects.create(nome='Joana Pagadora', whatsapp='21999990000')
        ListaCanais.objects.filter(pk__in=[self.a.pk, self.b.pk]).update(pagador=self.pagador)
        self.ma, self.mb = self.mens(self.a, -5), self.mens(self.b, -3)

    def enviar(self, **extra):
        dados = comprovante(**{'whatsapp': '5531988887777', 'contato_nome': 'Esposa', **extra})
        r = self.client.post(reverse('api:comprovantes'), dados, content_type='application/json',
                             HTTP_X_API_TOKEN=TOKEN)
        return Comprovante.objects.get(pk=r.json()['id']), r.json()

    def url(self, c):
        return reverse('financeiro:comprovante', args=[c.pk])

    def test_busca_lista_pessoas_para_escolher(self):
        c, _ = self.enviar()
        r = self.client.get(self.url(c), {'busca': 'joana'})
        self.assertContains(r, 'Joana Pagadora')
        self.assertContains(r, f'?pessoa=p{self.pagador.pk}')
        r = self.client.get(self.url(c), {'busca': 'raq'})
        self.assertContains(r, f'?pessoa=c{self.cliente.pk}')

    def test_escolher_pessoa_mostra_listas_dela_e_opcao_de_salvar(self):
        c, j = self.enviar()
        self.assertEqual(j['status'], 'aguardando')
        r = self.client.get(self.url(c), {'pessoa': f'p{self.pagador.pk}'})
        self.assertEqual(r.context['marcadas'], {self.ma.pk, self.mb.pk})
        self.assertTrue(r.context['pode_salvar_numero'])
        self.assertContains(r, 'Salvar o WhatsApp')

    def test_aprovar_salvando_numero_e_proximo_vem_sozinho(self):
        from clientes.models import NumeroPagamento
        c, _ = self.enviar()
        self.client.post(self.url(c), {'acao': 'aprovar', 'pessoa': f'p{self.pagador.pk}',
                                       'mensalidades': [self.ma.pk, self.mb.pk], 'salvar_numero': '1'})
        self.ma.refresh_from_db(); c.refresh_from_db()
        self.assertEqual(self.ma.status, 'pago')
        self.assertEqual(c.pagador_identificado, 'Joana Pagadora')
        n = NumeroPagamento.objects.get()
        self.assertEqual((n.pagador, n.nome), (self.pagador, 'Esposa'))
        # Próximo mês, mesmo número (sem o nono dígito): identificado e baixado sozinho
        prox = [m for m in Mensalidade.objects.filter(status='pendente') if m.lista_id in (self.a.pk, self.b.pk)]
        self.assertEqual(len(prox), 2)
        c2, j2 = self.enviar(whatsapp='553188887777', mensagem_id='999', arquivo_hash='c' * 64,
                             id_transacao='E999', valor='50.00')
        self.assertEqual(j2['pagador_identificado'], 'Joana Pagadora')
        self.assertEqual(j2['status'], 'baixado', j2['motivo'])

    def test_aprovar_sem_marcar_salvar_nao_cria_vinculo(self):
        from clientes.models import NumeroPagamento
        c, _ = self.enviar()
        self.client.post(self.url(c), {'acao': 'aprovar', 'pessoa': f'p{self.pagador.pk}',
                                       'mensalidades': [self.ma.pk]})
        self.assertFalse(NumeroPagamento.objects.exists())

    def test_numero_que_ja_e_de_outra_pessoa_nao_e_roubado(self):
        from clientes.models import NumeroPagamento
        from financeiro.baixa import salvar_numero
        salvou, texto = salvar_numero('11987654321', f'p{self.pagador.pk}')  # número da cliente Raquel
        self.assertFalse(salvou)
        self.assertIn('Raquel', texto)
        self.assertFalse(NumeroPagamento.objects.exists())

    def test_numero_extra_de_cliente_cobre_so_as_listas_sem_pagador(self):
        from financeiro.baixa import buscar_pagador, salvar_numero
        ListaCanais.objects.filter(pk=self.b.pk).update(pagador=None)
        self.assertTrue(salvar_numero('5531977776666', f'c{self.cliente.pk}')[0])
        nome, listas = buscar_pagador(whatsapp='31977776666')
        self.assertEqual(nome, 'Raquel')
        self.assertEqual(list(listas), [self.b])

    def test_desvincular_no_cadastro(self):
        from clientes.models import NumeroPagamento
        from financeiro.baixa import salvar_numero
        salvar_numero('5531988887777', f'p{self.pagador.pk}', 'Esposa')
        n = NumeroPagamento.objects.get()
        r = self.client.get(reverse('clientes:pagador_editar', args=[self.pagador.pk]))
        self.assertContains(r, 'Outros números que pagam')
        self.assertContains(r, 'Esposa')
        r = self.client.post(reverse('clientes:numero_pagamento_remover', args=[n.pk]))
        self.assertRedirects(r, reverse('clientes:pagador_editar', args=[self.pagador.pk]))
        self.assertFalse(NumeroPagamento.objects.exists())

    def test_sugere_pelo_nome_do_comprovante(self):
        from financeiro.baixa import sugerir_pessoas
        Cliente.objects.create(nome='Marilene de Amarante Rodrigues', whatsapp='51900000001')
        Cliente.objects.create(nome='Marilene Souza', whatsapp='51900000002')
        s = sugerir_pessoas('MARILENE DE AMARANTE RODRIGUES')
        self.assertEqual(s[0]['nome'], 'Marilene de Amarante Rodrigues')
        self.assertNotIn('Marilene Souza', [p['nome'] for p in s])
        Pagador.objects.create(nome='José Antônio Silva')
        self.assertEqual(sugerir_pessoas('JOSE ANTONIO DA SILVA')[0]['nome'], 'José Antônio Silva')
        self.assertEqual(sugerir_pessoas(''), [])

    def test_tela_mostra_sugestao_e_so_salvar_numero(self):
        from clientes.models import NumeroPagamento
        c, _ = self.enviar(pagador_nome='JOANA PAGADORA')
        r = self.client.get(self.url(c))
        self.assertEqual([p['chave'] for p in r.context['sugestoes']], [f'p{self.pagador.pk}'])
        self.assertContains(r, 'Parecidos com o pagador do comprovante')
        r = self.client.post(self.url(c), {'acao': 'vincular', 'pessoa': f'p{self.pagador.pk}'})
        self.assertRedirects(r, self.url(c))
        self.assertEqual(NumeroPagamento.objects.get().pagador, self.pagador)
        c.refresh_from_db()
        self.assertEqual(c.status, 'aguardando')
        self.assertFalse(Mensalidade.objects.filter(status='pago').exists())
        # Agora o número já identifica: sem sugestões e com as mensalidades da Joana
        r = self.client.get(self.url(c))
        self.assertEqual(r.context['sugestoes'], [])
        self.assertEqual(r.context['nome_pagador'], 'Joana Pagadora')
