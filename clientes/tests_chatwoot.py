from decimal import Decimal

from django.test import TestCase, override_settings

from listas.models import ListaCanais

from .chatwoot import organizar
from .models import Cliente, NumeroPagamento, Pagador


class ChatwootFalso:
    def __init__(self):
        self.contatos_ = {
            1: {'id': 1, 'name': 'Raquel', 'phone_number': '+5511987654321', 'contact_type': 'lead'},
            2: {'id': 2, 'name': 'Pai da Raquel', 'phone_number': '+551133334444', 'contact_type': 'lead'},
            3: {'id': 3, 'name': 'Esposa', 'phone_number': '+5511955556666', 'contact_type': 'customer'},
            4: {'id': 4, 'name': 'Estranho', 'phone_number': '+5511900000000', 'contact_type': 'lead'},
            5: {'id': 5, 'name': 'Só na outra caixa', 'phone_number': '+5521977778888', 'contact_type': 'lead'},
        }
        self.etq_contato = {1: ['vip'], 2: [], 3: ['cliente-iptv'], 4: [], 5: []}
        self.conversas = {
            1: [{'id': 10, 'inbox_id': 7, 'labels': ['suporte']}, {'id': 11, 'inbox_id': 8, 'labels': []}],
            2: [{'id': 20, 'inbox_id': 7, 'labels': []}],
            3: [{'id': 30, 'inbox_id': 7, 'labels': ['cliente-iptv']}],
            4: [{'id': 40, 'inbox_id': 7, 'labels': []}],
            5: [{'id': 50, 'inbox_id': 8, 'labels': []}],
        }
        self.aceita_tipo = True

    def caixas(self):
        return [{'id': 7, 'name': 'Celular'}, {'id': 8, 'name': 'Loja'}]

    def contatos(self):
        return list(self.contatos_.values())

    def contato(self, i):
        return self.contatos_[i]

    def etiquetas_contato(self, i):
        return list(self.etq_contato[i])

    def definir_etiquetas_contato(self, i, e):
        self.etq_contato[i] = e

    def conversas_contato(self, i):
        return self.conversas[i]

    def definir_etiquetas_conversa(self, cid, e):
        for lista in self.conversas.values():
            for c in lista:
                if c['id'] == cid:
                    c['labels'] = e

    def mudar_tipo(self, i, t):
        if self.aceita_tipo:
            self.contatos_[i]['contact_type'] = t


class OrganizarChatwootTests(TestCase):
    def setUp(self):
        raquel = Cliente.objects.create(nome='Raquel', whatsapp='11987654321')
        pai = Pagador.objects.create(nome='Pai', whatsapp='(11) 3333-4444')
        ListaCanais.objects.create(cliente=raquel, pagador=pai, nome='Sala', usuario='a', senha='x',
                                   valor_mensalidade=Decimal('30'))
        NumeroPagamento.objects.create(whatsapp='11955556666', nome='Esposa', pagador=pai)
        outro = Cliente.objects.create(nome='Outra caixa', whatsapp='21977778888')
        ListaCanais.objects.create(cliente=outro, nome='Q', usuario='b', senha='x')
        inativo = Cliente.objects.create(nome='Sem lista ativa', whatsapp='11900000000')
        ListaCanais.objects.create(cliente=inativo, nome='Velha', usuario='c', senha='x', ativa=False)
        self.cw = ChatwootFalso()

    def test_previa_nao_altera(self):
        r = organizar(self.cw, saida=lambda *_: None)
        self.assertEqual(r['contatos'], 3)
        self.assertEqual(r['etiqueta_contato'], 2)
        self.assertEqual(r['conversas'], 2)
        self.assertEqual(r['tipo'], 2)
        self.assertEqual(self.cw.etq_contato[1], ['vip'])
        self.assertEqual(self.cw.contatos_[1]['contact_type'], 'lead')
        self.assertEqual(r['sem_contato'], ['Outra caixa'])

    def test_aplicar_soma_etiquetas_e_so_na_caixa(self):
        organizar(self.cw, aplicar=True, saida=lambda *_: None)
        self.assertEqual(self.cw.etq_contato[1], ['vip', 'cliente-iptv'])
        self.assertEqual(self.cw.conversas[1][0]['labels'], ['suporte', 'cliente-iptv'])
        self.assertEqual(self.cw.conversas[1][1]['labels'], [])  # outra caixa
        self.assertEqual(self.cw.contatos_[2]['contact_type'], 'customer')
        self.assertEqual(self.cw.etq_contato[4], [])  # não é cliente ativo
        self.assertEqual(self.cw.etq_contato[5], [])  # sem conversa no Celular
        self.assertEqual(self.cw.etq_contato[3], ['cliente-iptv'])

    def test_tipo_recusado_avisa(self):
        self.cw.aceita_tipo = False
        r = organizar(self.cw, aplicar=True, saida=lambda *_: None)
        self.assertTrue(r['tipo_recusado'])
        self.assertEqual(self.cw.etq_contato[2], ['cliente-iptv'])


@override_settings(API_TOKEN_WHATSAPP='tok')
class ContatosAPITests(TestCase):
    def setUp(self):
        c = Cliente.objects.create(nome='Raquel', whatsapp='11987654321')
        ListaCanais.objects.create(cliente=c, nome='Sala', usuario='a', senha='x')
        v = Cliente.objects.create(nome='Antigo', whatsapp='11911112222')
        ListaCanais.objects.create(cliente=v, nome='Velha', usuario='b', senha='x', ativa=False)

    def test_sem_token(self):
        self.assertEqual(self.client.get('/api/v1/contatos/').status_code, 403)

    def test_lista_so_ativos(self):
        r = self.client.get('/api/v1/contatos/', HTTP_X_API_TOKEN='tok').json()
        self.assertEqual(r['contatos'], [{'numero': '1187654321', 'nome': 'Raquel'}])


class PadronizarTelefoneTests(TestCase):
    def test_formatos(self):
        from financeiro.baixa import numero_wa, padronizar_telefone as p
        self.assertEqual(p('51 99797-9715'), '+55 (51) 99797-9715')
        self.assertEqual(p('555197979715'), '+55 (51) 99797-9715')   # sem o 9, como no painel
        self.assertEqual(p('+5551997979715'), '+55 (51) 99797-9715')
        self.assertEqual(p('5196004115'), '+55 (51) 99600-4115')
        self.assertEqual(p('(51) 3333-4444'), '+55 (51) 3333-4444')    # fixo fica sem o 9
        self.assertEqual(p('99797-9715'), '99797-9715')                 # sem DDD: não mexe
        self.assertEqual(p(''), '')
        self.assertEqual(numero_wa('51 99797-9715'), '5551997979715')

    def test_salvar_padroniza(self):
        c = Cliente.objects.create(nome='A', whatsapp='51 9797-9715')
        self.assertEqual(c.whatsapp, '+55 (51) 99797-9715')
        p = Pagador.objects.create(nome='B', whatsapp='555133334444')
        self.assertEqual(p.whatsapp, '+55 (51) 3333-4444')

    def test_busca_acha_numero_sem_formatacao(self):
        from django.contrib.auth.models import User
        User.objects.create_user('u', password='p')
        self.client.login(username='u', password='p')
        Cliente.objects.create(nome='Andre', whatsapp='51 99797-9715')
        for termo in ('997979715', '99797-9715', '51 99797'):
            r = self.client.get('/clientes/', {'q': termo})
            self.assertContains(r, 'Andre', msg_prefix=termo)
            r = self.client.get('/busca/', {'q': termo})
            self.assertContains(r, 'Andre', msg_prefix=termo)


class BuscaSemAcentoTests(TestCase):
    def setUp(self):
        from django.contrib.auth.models import User
        User.objects.create_user('u', password='p')
        self.client.login(username='u', password='p')
        jose = Cliente.objects.create(nome='José Conceição', whatsapp='51 99797-9715')
        joao = Cliente.objects.create(nome='Joao Sem Acento', whatsapp='51 99111-2222')
        ListaCanais.objects.create(cliente=jose, nome='Sala', usuario='josesala', senha='x')
        ListaCanais.objects.create(cliente=joao, nome='Quarto', usuario='joaoq', senha='x')

    def test_telas(self):
        casos = [('jose', 'José Conceição'), ('CONCEICAO', 'José Conceição'), ('conceição josé', 'José Conceição'),
                 ('joão', 'Joao Sem Acento'), ('997979715', 'José Conceição')]
        for termo, nome in casos:
            for url in ('/clientes/', '/busca/', '/listas/', '/mensalidades/'):
                if url in ('/listas/', '/mensalidades/') and termo.isdigit():
                    continue
                r = self.client.get(url, {'q': termo})
                self.assertEqual(r.status_code, 200, url)
                if url != '/mensalidades/':
                    self.assertContains(r, nome, msg_prefix=f'{url} {termo}')
        r = self.client.get('/clientes/', {'q': 'jose'})
        self.assertNotContains(r, 'Joao Sem Acento')

    def test_busca_do_comprovante(self):
        from financeiro.baixa import buscar_pessoas
        self.assertEqual([p['nome'] for p in buscar_pessoas('conceicao')], ['José Conceição'])
