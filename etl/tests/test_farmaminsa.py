import pytest
from farmaminsa import cents, parse, update

META = dict(id='farmaminsa-x', pharmacy='X', file='x.pdf', period='2026-11', rows=40)
CABECERA = 'BOTICA X\nLISTA DE PRECIOS NOVIEMBRE 2026\nCODIGO\nN° SISMED DESCRIPCION\n'

def test_cents():
    assert [cents(x) for x in ('0.388', '0.036', '2', '1.1', '4.975', '0.004')] == [39, 4, 200, 110, 498, 0]

def test_formats_and_split_rows():
    page = CABECERA + '\n'.join([
        ' 1   56      ACETAZOLAMIDA -  - 250 mg - TABLET            0.388',
        ' 2   00200   ACIDO FOLICO 500 æg (0.5 mg)     TABLET       0.02',
        " 3   0'0670  AMITRIPTILINA CLORHIDRATO 25 mg  TABLET       0.23",
        '     00725   AMOXICILINA + ACIDO CLAVULANICO 60  SUSPEN    4.22',
        ' 4           mL 250 mg +',
        ' 5   02309   CLOTRIMAZOL 20 mL 1 g/100 mL     SOLUCI       2',
        ' 6   02329   CLOTRIMAZOL 20 g 10 g/100 g      CREMA        1.1',
        *(f' {n}  0{n}00   PRODUCTO DE PRUEBA {n} mg       TABLET       0.{n}' for n in range(10, 41)),
        *(f' {n}   00{n}00   PRODUCTO DE PRUEBA {n} mg       TABLET       0.{n}1' for n in (7, 8, 9))])
    rows, audit = parse([page], META, {})
    by_code = {r['sismedCode']: r for r in rows}
    assert by_code['00056']['description'] == 'ACETAZOLAMIDA - 250 mg - TABLET'
    assert by_code['00056']['unitPriceCents'] == 39
    assert by_code['00200']['description'] == 'ACIDO FOLICO 500 µg (0.5 mg)'
    assert by_code['02329']['unitPriceCents'] == 110
    assert by_code['00056']['pricingBasis']['unitLabel'] == 'por tableta'
    assert by_code['00200']['pricingBasis']['unitLabel'] == 'por tableta'
    assert by_code['02329']['pricingBasis']['unitLabel'] is None      # una crema no dice si es un tubo
    assert '00725' not in by_code and '00670' not in by_code
    assert {e['row'] for e in audit['excluded']} >= {3, 4}      # ilegibles o ausentes: constan, no se adivinan

def test_rejects_changed_format():
    with pytest.raises(ValueError, match='demasiadas filas'):
        parse([CABECERA + ' 1   00056   ACETAZOLAMIDA 250 mg   TABLET   0.38'], META, {})

def test_update_replaces_whole_pharmacies_only():
    src = lambda i: dict(id=i)
    row = lambda p, n, i: dict(id=f'{p}:{n}', pharmacyId=p, source=src(i))
    data = {k: [] for k in ('drugs', 'prices', 'clinics', 'centers', 'nationalPrices')}
    data.update(institutionalPrices=[row('a', 1, 'a-oct'), row('b', 1, 'b-oct')], manifest=dict(artifacts={}, sources=[]))
    out = update(data, {'a': [row('a', 9, 'a-dic')]}, '2026-12-16T00:00:00Z')
    assert [r['id'] for r in out['institutionalPrices']] == ['a:9', 'b:1']
    assert [s['id'] for s in out['manifest']['sources']] == ['a-dic', 'b-oct']
    with pytest.raises(ValueError, match='reducción anómala'):
        update(data, {'a': []}, 'x')
