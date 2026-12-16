"""Actualiza las listas FARMAMINSA del dataset con PDF oficiales ya revisados.

    python etl/farmaminsa.py CARPETA_CON_LOS_PDF

No se ejecuta en Actions: cada lista nueva se revisa a mano y se fija en farmaminsa_listas.json con su periodo, número de
filas y SHA-256. Las boticas que no están ahí conservan la lista que tenían. Una fila partida en varias líneas, con un
código raro o sin columnas claras se excluye; nunca se completa por proximidad. Los PDF no se publican en el repositorio.
"""
from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
import json
from pathlib import Path
import re
import sys
from pricing_basis import institutional_basis
from refresh import COLLECTIONS, ROOT, encode

ROW = re.compile(r"^\s*(\d{1,3})\s+(\S{2,8})\s+(\S.*)$")
MONEY = re.compile(r"(?:S/\s*)?(\d{1,4}(?:\.\d{1,3})?)\s*$")
BASE = 'https://www.digemid.minsa.gob.pe/Archivos/MedicamentosFarmacia/'
LICENSE = 'Licencia específica no confirmada; archivo público DIGEMID, conservar atribución'
# Letras de la página de códigos 850 leídas como Latin-1 en los PDF: «500 æg» es «500 µg» y «70ø» es «70°».
MOJIBAKE = str.maketrans({'æ': 'µ', 'à': 'Ó', 'ø': '°', '§': 'º'})

def cents(text):
    """Céntimos enteros, como pide el esquema: 0.388 → 39. Un importe que redondea a cero no se publica."""
    return int((Decimal(text) * 100).quantize(Decimal(1), ROUND_HALF_UP))

def parse(pages, meta, source):
    result, excluded, seen = [], [], set()
    for page_no, text in enumerate(pages, 1):
        lines = [line for line in text.splitlines() if line.strip()]
        for i, line in enumerate(lines):
            match = ROW.match(line)
            if not match or not MONEY.search(match[3]):
                continue
            number, code, body = int(match[1]), match[2], match[3]
            if number in seen or number > meta['rows']:
                raise ValueError(f"{meta['file']}: fila {number} repetida o inesperada")
            seen.add(number)
            amount = MONEY.search(body)
            # Surco 2 deja campos vacíos entre guiones («X -  - 250 mg»): se quitan antes de separar columnas.
            text_part = re.sub(r"\s*-(?:\s+-)+\s+", " - ", body[:amount.start()].strip())
            columns = [c for c in re.split(r"\s{2,}", text_part) if c]
            following = lines[i + 1].strip() if i + 1 < len(lines) else ''
            broken = following and not ROW.match(lines[i + 1]) and not re.match(r'P[aá]gina ', following)
            # Una línea suelta justo encima (sin ser la cabecera) es el principio de esta fila partida.
            above = lines[i - 1] if i else ''
            broken = broken or (number > 1 and above and not ROW.match(above) and i > 4)
            if re.fullmatch(r'\d{2,4}', code):
                code = code.zfill(5)              # el PDF perdió los ceros de la izquierda
            reason = ('código SISMED no numérico' if not re.fullmatch(r'\d{5}', code) else
                      'fila partida en varias líneas' if broken else
                      'columnas ambiguas' if len(columns) not in (1, 2) or len(columns[0]) < 5 else
                      'importe menor de un céntimo' if cents(amount[1]) < 1 else None)
            if reason:
                excluded.append(dict(row=number, page=page_no, reason=reason))
                continue
            description = columns[0].translate(MOJIBAKE)
            row = dict(id=f"{meta['id']}:{number}", pharmacyId=meta['id'], pharmacy=meta['pharmacy'], sismedCode=code,
                       description=description, presentation=columns[1] if len(columns) == 2 else None,
                       unitPriceCents=cents(amount[1]), period=meta['period'], page=page_no, source=source)
            row['pricingBasis'] = institutional_basis(row)
            result.append(row)
    missing = sorted(set(range(1, meta['rows'] + 1)) - seen)
    excluded += [dict(row=n, page=None, reason='fila partida en varias líneas') for n in missing]
    if len(missing) > meta['rows'] * .05 or len(result) < meta['rows'] * .7:
        raise ValueError(f"{meta['file']}: demasiadas filas sin leer; revisar el formato")
    return result, dict(file=meta['file'], rows=meta['rows'], accepted=len(result), excluded=excluded)

def read(folder, meta, timestamp):
    from pypdf import PdfReader
    raw = (folder / meta['file']).read_bytes()
    if sha256(raw).hexdigest() != meta['sha256']:
        raise ValueError(f"{meta['file']}: distinto del revisado")
    pages = [p.extract_text(extraction_mode='layout') for p in PdfReader(folder / meta['file']).pages]
    if not re.search(rf"{meta['month']}\s*-?\s*{meta['period'][:4]}", pages[0].upper()):
        raise ValueError(f"{meta['file']}: periodo distinto del revisado")
    source = dict(id=meta['id'], name=f"{meta['pharmacy']} · lista de precios", url=BASE + meta['file'], cutoff=meta['cutoff'],
                  retrievedAt=timestamp, sha256=meta['sha256'], license=LICENSE, coverage='sample')
    return parse(pages, meta, source)

def update(dataset, lists, timestamp):
    """Sustituye enteras las boticas de `lists` (id → filas) y rehace el manifiesto."""
    result = json.loads(json.dumps(dataset))
    old = Counter(r['pharmacyId'] for r in dataset['institutionalPrices'])
    merged = []
    for pharmacy in dict.fromkeys([*old, *lists]):
        rows = lists.get(pharmacy)
        if rows is not None and len(rows) < old[pharmacy] * .5:
            raise ValueError(f'{pharmacy}: reducción anómala; requiere revisión')
        merged += rows if rows is not None else [r for r in dataset['institutionalPrices'] if r['pharmacyId'] == pharmacy]
    result['institutionalPrices'] = merged
    blob = encode(merged)
    result['manifest']['artifacts']['institutionalPrices.json'] = dict(sha256=sha256(blob).hexdigest(), bytes=len(blob))
    used = {json.dumps(r['source'], sort_keys=True): r['source'] for k in COLLECTIONS for r in result[k]}
    for d in result['drugs']:
        if d.get('essentialSource'):
            used[json.dumps(d['essentialSource'], sort_keys=True)] = d['essentialSource']
    result['manifest']['sources'] = list(used.values())
    result['manifest']['generatedAt'] = timestamp
    return result

def main(folder):
    timestamp = datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z')
    lists, audits = {}, []
    for meta in json.loads((ROOT / 'etl/farmaminsa_listas.json').read_text()):
        lists[meta['id']], audit = read(Path(folder), meta, timestamp)
        audits.append(audit)
    result = update(json.loads((ROOT / 'data/dataset.json').read_bytes()), lists, timestamp)
    raw = encode(result)
    (ROOT / 'data/dataset.json').write_bytes(raw)
    (ROOT / 'data/snapshot.json').write_bytes(encode(dict(version=sha256(raw).hexdigest(), bytes=len(raw), generatedAt=timestamp)))
    for a in audits:
        print(a['file'], f"{a['accepted']} de {a['rows']} filas;", dict(Counter(e['reason'] for e in a['excluded'])))

if __name__ == '__main__':
    main(sys.argv[1])
