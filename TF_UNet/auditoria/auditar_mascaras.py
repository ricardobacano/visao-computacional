"""Auditoria posterior das máscaras originais. Não exclui dados ou altera métricas.

Uso: python auditar_mascaras.py annotations.tar.gz splits.json --output mascaras_sem_animal.json
"""
import argparse
import hashlib
import io
import json
import tarfile
from pathlib import Path

import numpy as np
from PIL import Image


def audit(archive, splits_file):
    md5 = hashlib.md5()
    with open(archive, 'rb') as f:
        for block in iter(lambda: f.read(1024 * 1024), b''):
            md5.update(block)
    assert md5.hexdigest() == '95a8c909bbe2e81eed6a22bccdf3f68f', 'Arquivo diferente das anotações originais usadas no estudo.'
    splits = json.loads(Path(splits_file).read_text())['ids']
    lookup = {identifier: split for split, ids in splits.items() for identifier in ids}
    empty = {k: [] for k in splits}
    examined = set()
    with tarfile.open(archive, 'r|gz') as tar:
        for member in tar:
            if not (member.isfile() and member.name.startswith('annotations/trimaps/') and member.name.endswith('.png')):
                continue
            identifier = Path(member.name).stem
            if identifier not in lookup:
                continue
            with Image.open(io.BytesIO(tar.extractfile(member).read())) as image:
                a = np.asarray(image)
                assert a.ndim == 2 and np.isin(a, [1, 2, 3]).all()
                if not np.any(a == 1):
                    values, counts = np.unique(a, return_counts=True)
                    empty[lookup[identifier]].append({'id': identifier, 'labels': {str(int(k)): int(v) for k, v in zip(values, counts)}})
            examined.add(identifier)
    assert examined == set(lookup), 'Máscaras ausentes ou não examinadas.'
    for values in empty.values():
        values.sort(key=lambda item: item['id'])
    return {'archive_md5': md5.hexdigest(), 'examined': len(examined),
            'counts_without_animal': {k: len(v) for k, v in empty.items()}, 'without_animal': empty,
            'note': 'Auditoria posterior somente de leitura. As 14 máscaras permanecem nos resultados originais.'}


if __name__ == '__main__':
    p = argparse.ArgumentParser()
    p.add_argument('annotations_tar_gz')
    p.add_argument('splits_json')
    p.add_argument('--output', default='mascaras_sem_animal.json')
    a = p.parse_args()
    r = audit(a.annotations_tar_gz, a.splits_json)
    Path(a.output).write_text(json.dumps(r, ensure_ascii=False, indent=2))
    print(json.dumps(r['counts_without_animal'], ensure_ascii=False))
