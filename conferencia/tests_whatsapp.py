from unittest import mock

from django.test import override_settings
from django.urls import reverse

from . import escrita
from .models import AcessoPainel, OperacaoPainel
from .operacoes import executar_whatsapp, planejar_whatsapp, whatsapp_para_painel
from .tests_operacoes import Base, TOKENS, acesso
from .leitura import salvar_leitura


@override_settings(**TOKENS)
class WhatsAppPaineisTests(Base):
    def setUp(self):
        super().setUp()
        # Cliente: +55 (51) 90000-0001. k1 sem o 9, b1 vazio, k2 com outro número.
        salvar_leitura('knewcms', [acesso('k1', painel_id='11', whatsapp='555100000001'),
                                   acesso('k2', dias=40, painel_id='12', whatsapp='5551988887777')])
        salvar_leitura('bit', [acesso('b1', whatsapp='')])

    def test_formato_do_painel(self):
        self.assertEqual(whatsapp_para_painel('51 9797-9715'), '5551997979715')
        self.assertEqual(whatsapp_para_painel('9797-9715'), '')

    def test_planejar(self):
        ajustar, diferentes = planejar_whatsapp()
        self.assertEqual({i['acesso'].usuario: i['para'] for i in ajustar},
                         {'k1': '5551900000001', 'b1': '5551900000001'})
        self.assertEqual([d['acesso'].usuario for d in diferentes], ['k2'])

    def test_knewcms_mantem_senha_e_pais_e_confere(self):
        item = {'id': 11, 'username': 'k1', 'password': 'segredo', 'country': 'Brasil', 'notes': 'sala',
                'whatsapp': '555100000001'}
        gravado = dict(item, whatsapp='5551900000001')
        with mock.patch.object(escrita, '_knewcms', side_effect=[{'items': [item]}, {}, {'items': [gravado]}]) as k:
            escrita.alterar_whatsapp_knewcms(AcessoPainel.objects.get(usuario='k1'), '5551900000001')
        self.assertEqual(k.call_args_list[1].kwargs['corpo'],
                         {'password': 'segredo', 'whatsapp': '5551900000001', 'country': 'Brasil', 'notes': 'sala'})

    def test_bit_que_ignora_o_campo_para_o_lote_do_bit(self):
        with mock.patch.object(escrita, '_bit', return_value={'whatsapp': ''}), \
             mock.patch.object(escrita, 'alterar_whatsapp_knewcms') as knew:
            feitos, falhas, restantes = executar_whatsapp(self.user)
        self.assertEqual([f['acesso'].usuario for f in feitos], ['k1'])
        self.assertEqual(len(falhas), 1)
        self.assertIn('não mudou', falhas[0][1])
        self.assertEqual(AcessoPainel.objects.get(usuario='k1').whatsapp, '5551900000001')
        self.assertEqual(restantes, 1)
        self.assertEqual(OperacaoPainel.objects.filter(status='falha').count(), 1)
        knew.assert_called_once()

    def test_testar_com_um(self):
        with mock.patch.object(escrita, 'alterar_whatsapp_knewcms') as knew, \
             mock.patch.object(escrita, 'alterar_whatsapp_bit') as bit:
            r = self.client.post(reverse('conferencia:whatsapp_paineis'), {'confirmo': '1', 'quantidade': '1'})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(OperacaoPainel.objects.filter(status='ok').count(), 1)
        self.assertEqual(knew.call_count + bit.call_count, 1)

    def test_tela(self):
        r = self.client.get(reverse('conferencia:whatsapp_paineis'))
        self.assertContains(r, '5551900000001')
        self.assertContains(r, 'número diferente do cadastro')
