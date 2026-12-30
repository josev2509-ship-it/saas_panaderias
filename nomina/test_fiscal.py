from datetime import date,datetime
from decimal import Decimal as D
from unittest.mock import patch
from uuid import uuid4

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.utils import timezone

from contabilidad.models import AsientoContable, PeriodoContable
from tesoreria.models import MovimientoTesoreria
from . import fiscal, payment_services as pagos, remesas, regalia_services
from .cortes import cortes_regalia
from .documents import payment_receipt_pdf, regalia_pdf
from .models import AcumuladoInicialRegalia, EvidenciaFiscalNomina, ParametroLegalNomina
from .payroll_engine import ensure_legal_parameters
from .test_remesas import Accounts


DEC=date(2026,12,31)
JAN=date(2027,1,5)


class BaseFiscal(Accounts):
    isr_original = D("200")

    def preparar_detalle(self):
        # Fijar el reparto al aprobar, sin reescribir la nómina tras reconocer la deuda.
        if not self.isr_original:
            self.detail.otros_descuentos+=self.detail.isr
            self.detail.isr=0
            self.detail.save(update_fields=("isr","otros_descuentos"))
    def setUp(self):
        super().setUp()
        self.compania=self.company
        law=ensure_legal_parameters(self.company,DEC)
        law.estado_verificacion="VERIFICADO"
        self.assertTrue(law.fuentes)
        law.save()
        law.pk=None
        law.version=40
        law.nombre="Sintético enero; no habilita servicios reales"
        law.vigente_desde=JAN.replace(day=1)
        law.vigente_hasta=JAN.replace(day=31)
        law.save()
        self.escala=law
        PeriodoContable.objects.create(empresa=self.company,anio=2027,mes=1,fecha_inicio=JAN.replace(day=1),
            fecha_fin=JAN.replace(day=31),estado="ABIERTO",creado_por=self.user)
        self.clock=patch("nomina.fiscal.timezone.localdate",return_value=JAN)
        self.clock.start()
        self.addCleanup(self.clock.stop)

    def pagar(self,o,fecha,monto,**kw):
        return pagos.register_payment(**dict(dict(context=self.context,obligation=o,date=fecha,amount=D(monto),
            method="TRANSFERENCIA",idempotency_key=str(uuid4()),account=self.bank),**kw))

    def atraso(self, retenido=0, **kw):
        self.assertEqual(self.detail.isr, D(retenido))
        return dict(dict(context=self.context,obligacion=self.due,hecho=JAN,registro=JAN,referencia="ATR-2026-01",
            soporte="Expediente de remuneración ordinaria",clasificacion="ORDINARIO_UNICO",
            eventual="DISPONIBLE",base_mes=30000,retenido_mes=0),**kw)


class Fiscal(BaseFiscal,TestCase):
    def anual(self):
        AcumuladoInicialRegalia.objects.create(empresa=self.company, empleado=self.employee, anio=2026,
            cobertura_desde=date(2026,1,1),cobertura_hasta=date(2026,11,30),importe_elegible=D(590000),
            descripcion_fuente="LAB-12 MESES",creado_por=self.user)
        r=regalia_services.calculate_regalia(empresa=self.company, employee=self.employee, year=2026,improvement=30000)
        self.assertEqual((r.total_base,r.duodecima,r.mejora_acordada,r.total_reconocido),(600000,50000,30000,80000))
        self.assertEqual(r.estado,"CALCULADA")
        r.estado="PENDIENTE_PAGO"
        r.aprobado_en=timezone.make_aware(datetime(2026,12,15,10))
        r.aprobado_por=self.user
        r.save()
        o=pagos.ensure_regalia_obligation(context=self.context,regalia=r)
        o=pagos.recognize_obligation(context=self.context,obligation=o)
        self.assertTrue(o.asiento_reconocimiento_id,o.incidencia)
        return o,dict(context=self.context,obligacion=o,hecho=DEC,registro=DEC,referencia="N-ENSAYO",
                    soporte="Acta especial de navidad, sin participación",clasificacion="MEJORA_NAVIDAD_NO_ORDINARIA",
                    eventual="DISPONIBLE",base_mes=30000,retenido_mes=0)

    def test_mejora_con_expediente_regalia_cortes_isr_neto_y_remesa(self):
        o,args=self.anual()
        with self.assertRaises(ValidationError):
            self.pagar(o,DEC,80000)
        f=fiscal.sustentar(**args)
        self.assertEqual(fiscal.sustentar(**args).pk,f.pk)
        self.assertEqual((f.datos["legal_exenta"],f.datos["mejora"], f.datos["ordinario"]),
                         ("50000.00","30000.00","600000.00"))
        self.assertEqual((f.datos["tss_adicional"],f.datos["infotep_adicional"]),("0.00","0.00"))
        self.assertEqual(f.asiento.total_credito,D("4195.85"))
        with self.assertRaises(ValidationError):
            self.pagar(o,DEC,80000)
        self.assertEqual(cortes_regalia(o,[date(2026,12,18)])[0]["saldo"],80000)
        p=self.pagar(o,DEC,"75804.15")
        o.refresh_from_db()
        self.assertEqual((o.estado,o.importe_pagado,o.saldo_pendiente),("PAGADA",D("75804.15"),0))
        self.assertEqual(pagos.check_internal_consistency(o)["incidencias"],[])
        self.assertEqual(cortes_regalia(o,[DEC])[-1]["saldo"],0)
        rem=remesas.terceros(o)
        self.assertEqual(len(rem),1)
        r=remesas.remitir(**self.data(obligacion=o,linea=rem[0]["linea"],monto=D("4195.85"),fecha=DEC))
        self.assertEqual(remesas.terceros(o)[0]["pendiente"],0)
        from django.urls import reverse
        self.assertContains(self.client.get(reverse("nomina:remesas",args=[o.pk])),"ISR")
        self.assertContains(self.client.get(reverse("nomina:sustento",args=[o.pk])),"N-ENSAYO")

        self.bank.refresh_from_db()
        self.assertEqual(self.bank.saldo,20000)
        self.assertTrue(regalia_pdf(o.regalia).startswith(b"%PDF"))
        self.assertTrue(payment_receipt_pdf(p).startswith(b"%PDF"))
        self.assertTrue(bytes(r.comprobante).startswith(b"%PDF"))
        r=remesas.revertir_remesa(context=self.context,remesa=r,motivo="Retorno de ISR sustentado")
        self.assertEqual(remesas.terceros(o)[0]["pendiente"],D("4195.85"))

    def test_no_rebautiza_exceso_ni_infiere_clasificacion(self):
        o,opts=self.anual()
        for new in (dict(clasificacion="UTILIDADES"),dict(soporte=""),dict(hecho=date(2027,1,2)),dict(retenido_mes=30000)):
            with self.assertRaises(ValidationError):
                fiscal.sustentar(**dict(opts,**new))
        self.assertFalse(EvidenciaFiscalNomina.objects.exists())





    def test_maximo_fiscal_de_fuente_propia_y_tenant(self):
        from dataclasses import replace
        from django.core.exceptions import PermissionDenied
        from django.contrib.auth.models import User
        from django.urls import reverse
        o,req=self.anual()
        u=User.objects.create_user("fiscal-lectura-denegada")
        with self.assertRaises(PermissionDenied):
            fiscal.sustentar(**dict(req,context=replace(self.context,usuario=u)))
        r=o.regalia
        r.fuentes_detalle.update(importe_elegible=1)
        with self.assertRaises(ValidationError):
            fiscal.sustentar(**req)
        self.client.force_login(u)
        self.assertIn(self.client.get(reverse("nomina:sustento",args=[o.pk])).status_code,(302,403))
        self.assertFalse(EvidenciaFiscalNomina.objects.exists())
        self.assertFalse(MovimientoTesoreria.objects.exists())

    def test_pago_igual_base_parcial_y_soporte_duplicado(self):
        o,req=self.anual()
        with patch("nomina.fiscal.auditar",side_effect=RuntimeError),self.assertRaises(RuntimeError):
            fiscal.sustentar(**req)
        self.assertEqual(AsientoContable.objects.count(),2)
        self.assertFalse(EvidenciaFiscalNomina.objects.exists())
        o.refresh_from_db()
        self.assertEqual((o.importe_reconocido,o.saldo_pendiente),(80000,80000))
        f=fiscal.sustentar(**req)
        self.pagar(o,DEC,"20000")
        o.refresh_from_db()
        self.assertEqual((o.importe_pagado,o.saldo_pendiente),(20000,D("55804.15")))
        with self.assertRaises(ValidationError):
            self.pagar(o,DEC,"60000")
        self.assertEqual(fiscal.sustentar(**req).pk,f.pk)
        self.pagar(o,DEC,"55804.15")
        self.assertEqual(fiscal.fuentes(o).pk,f.pk)
        self.assertEqual(AsientoContable.objects.filter(origen_tipo="ISR_DIFERIDO_RRHH").count(),1)
        o.refresh_from_db()
        self.assertEqual((o.estado,o.importe_pagado,o.saldo_pendiente),("PAGADA",D("75804.15"),0))

    def test_retencion_anterior_con_declaracion_no_duplica(self):
        req=self.atraso(200,base_mes="26618.33",eventual="PREVIO",hecho=DEC,declaracion="IR-3 sintético diciembre")
        ev=fiscal.sustentar(**req)
        self.assertIsNone(ev.asiento_id)
        self.assertEqual((ev.periodo,ev.datos["isr_anterior"],ev.datos["adicional"]),("2026-12","200.00","0.00"))
        self.pagar(self.due,JAN,9000)
        self.assertEqual(AsientoContable.objects.count(),2)

    def test_omision_bloquea_hasta_rectificar_sin_reabrir(self):
        req=self.atraso(200,base_mes="30000",eventual="RECTIFICACION",hecho=DEC,declaracion="Rectificativa LAB")
        old=fiscal.omision(context=self.context,obligacion=self.due,hecho=DEC,declaracion="Omisión LAB",referencia="ORG-2026")
        with self.assertRaises(ValidationError):
            fiscal.sustentar(**req)
        with self.assertRaises(ValidationError):
            self.pagar(self.due,JAN,9000)
        with self.assertRaises(ValidationError):
            fiscal.sustentar(**dict(req,eventual="PREVIO",base_mes="26618.33"))
        PeriodoContable.objects.filter(empresa=self.company,mes=12).update(estado="CERRADO")
        row=fiscal.sustentar(**dict(req,original=old))
        self.assertEqual((row.anterior_id,row.periodo,row.asiento.fecha),(old.pk,"2026-12",JAN))
        self.assertEqual(row.asiento.total_credito,D("507.25"))
        self.pagar(self.due,JAN,"8492.75")
        self.detail.refresh_from_db()
        self.assertEqual((self.detail.isr,self.detail.neto),(200,9000))
        self.assertEqual(EvidenciaFiscalNomina.objects.count(),2)
        self.assertEqual(MovimientoTesoreria.objects.count(),1)
        with self.assertRaises(ValidationError):
            fiscal.sustentar(**dict(req,original=old,referencia="SEGUNDO"))

    def test_impide_cruce_sin_tabla_o_doble_retencion(self):
        with self.assertRaises(ValidationError):
            fiscal.sustentar(**self.atraso(200))
        ParametroLegalNomina.objects.filter(pk=self.escala.pk).update(estado_verificacion="PENDIENTE")
        with self.assertRaises(ValidationError):
            fiscal.sustentar(**self.atraso(200))
        self.assertFalse(EvidenciaFiscalNomina.objects.exists())


class Disponibilidad(BaseFiscal,TestCase):
    isr_original=0

    def test_formulario_respaldo_de_atraso(self):
        from django.urls import reverse
        u=reverse("nomina:sustento",args=[self.due.pk])
        ready=self.atraso()
        self.assertContains(self.client.get(u),"Fecha acreditada")
        self.assertFalse(EvidenciaFiscalNomina.objects.exists())
        fields={k:v for k,v in ready.items() if k not in ("context","obligacion")}
        self.assertRedirects(self.client.post(u,fields),u)
        self.due.refresh_from_db()
        self.assertEqual(self.due.saldo_pendiente,D("8292.75"))
        self.user.is_superuser=False
        self.user.save()
        self.assertEqual(self.client.get(u).status_code,403)
        self.assertEqual(self.client.post(u,fields).status_code,403)

    def test_primera_disponibilidad_enero_con_retencion(self):
        req=self.atraso()
        with self.assertRaises(ValidationError):
            self.pagar(self.due,JAN,9000)
        ev=fiscal.sustentar(**req)
        self.assertEqual(ev.datos["devengo"],"2026-12-31")
        self.assertEqual((ev.periodo,ev.asiento.fecha,ev.datos["base"]),("2027-01",JAN,"9400.00"))
        self.assertEqual(ev.asiento.total_debito,D("707.25"))
        p=self.pagar(self.due,JAN,"8292.75")
        self.due.refresh_from_db()
        self.assertEqual((p.fecha,self.due.saldo_pendiente,self.due.estado),(JAN,0,"PAGADA"))
        self.assertEqual(AsientoContable.objects.filter(origen_tipo="NOMINA_RECONOCIMIENTO").count(),1)
        self.assertEqual(pagos.check_internal_consistency(self.due)["incidencias"],[])
