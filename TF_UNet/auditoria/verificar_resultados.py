"""Conferência documental e numérica; não treina nem executa o notebook."""
import argparse
import csv
import hashlib
import io
import json
import zipfile
from pathlib import Path


def read_json(z, path):
    return json.loads(z.read(path))


def csv_rows(z, path):
    return list(csv.DictReader(io.StringIO(z.read(path).decode())))


def audit(results_zip, notebook_path):
    z = zipfile.ZipFile(results_zip)
    code = z.read('codigo/unet_project.py')
    sha = hashlib.sha256(code).hexdigest()
    nb = json.loads(Path(notebook_path).read_text())
    scripts = [''.join(c['source']).split('\n', 1)[1] for c in nb['cells']
               if c['cell_type'] == 'code' and ''.join(c['source']).startswith('%%writefile')]
    assert len(scripts) == 1
    nb_sha = hashlib.sha256((scripts[0].rstrip() + '\n').encode()).hexdigest()
    assert nb_sha == sha, 'Código incorporado no notebook diferente do código exportado.'
    splits = read_json(z, 'dados/splits.json')
    ids = splits['ids']
    assert {k: len(v) for k, v in ids.items()} == splits['counts']
    for left, right in [('train', 'val'), ('train', 'test'), ('val', 'test')]:
        assert not set(ids[left]) & set(ids[right])
    records = read_json(z, 'dados/auditoria.json')['records']
    hashes = [r['sha256_pixels'] for r in records]
    assert len(hashes) == len(set(hashes))
    experiments, per_image = [], []
    for name in ['A_sem_aumento', 'B_com_aumento']:
        prefix = 'experimentos/' + name + '/'
        m = read_json(z, prefix + 'metrics_test.json')
        cfg = read_json(z, prefix + 'config.json')
        assert cfg == m['config']
        assert cfg['code_sha256'] == sha
        assert cfg['fingerprint'] == splits['fingerprint']
        cm = m['confusion_matrix']
        tp = [cm[i][i] for i in range(3)]
        real = [sum(row) for row in cm]
        pred = [sum(row[i] for row in cm) for i in range(3)]
        iou = [tp[i] / (real[i] + pred[i] - tp[i]) for i in range(3)]
        dice = 2 * tp[0] / (real[0] + pred[0])
        accuracy = sum(tp) / sum(real)
        assert sum(real) == len(ids['test']) * cfg['size']**2
        for key, computed in [('iou_animal', iou[0]), ('dice_animal', dice),
                              ('miou', sum(iou) / 3), ('pixel_accuracy', accuracy)]:
            assert abs(m[key] - computed) < 1e-12, key
        for k, computed in zip(['animal', 'fundo', 'contorno'], iou):
            assert abs(m['iou_por_classe'][k] - computed) < 1e-12
        rows = csv_rows(z, prefix + 'per_image.csv')
        assert len(rows) == len(ids['test'])
        assert len({r['id'] for r in rows}) == len(rows)
        assert {r['id'] for r in rows} == set(ids['test'])
        per_image.append({r['id']: float(r['iou_animal']) for r in rows})
        h = csv_rows(z, prefix + 'history.csv')
        assert [int(r['epoch']) for r in h] == list(range(1, len(h) + 1))
        best = max(h, key=lambda r: float(r['val_miou']))
        assert int(best['epoch']) == m['best_epoch']
        experiments.append({'name': name, 'epochs': len(h), 'best_epoch': m['best_epoch'],
                            'metrics': {k: m[k] for k in ['iou_animal', 'dice_animal', 'miou', 'pixel_accuracy', 'iou_por_classe']},
                            'val_miou_epoch23': float(h[22]['val_miou'])})
    comparisons = {'b_higher': sum(per_image[1][k] > per_image[0][k] for k in per_image[0]),
                   'equal': sum(per_image[1][k] == per_image[0][k] for k in per_image[0]),
                   'b_lower': sum(per_image[1][k] < per_image[0][k] for k in per_image[0])}
    return {'status': 'passed', 'code_sha256': sha, 'notebook_code_sha256': nb_sha,
            'notebook_cells': len(nb['cells']),
            'notebook_execution_counts': sum(c.get('execution_count') is not None for c in nb['cells']),
            'notebook_outputs': sum(len(c.get('outputs', [])) for c in nb['cells']),
            'data_counts': splits['counts'], 'pixel_duplicates': len(hashes) - len(set(hashes)),
            'experiments': experiments, 'per_image_comparisons': comparisons,
            'iou_animal_gain_pp': 100 * (experiments[1]['metrics']['iou_animal'] - experiments[0]['metrics']['iou_animal']),
            'limitations': ['Inspeção do notebook distribuído, sem saídas da sessão do Colab.',
                            'Não houve novo treinamento ou inferência com os checkpoints nesta auditoria.',
                            'Consistência dos registros não prova integridade de toda a sessão remota.']}


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('resultados_zip')
    parser.add_argument('notebook')
    parser.add_argument('--output', default='verificacao_resultados.json')
    args = parser.parse_args()
    result = audit(args.resultados_zip, args.notebook)
    Path(args.output).write_text(json.dumps(result, indent=2, ensure_ascii=False))
    print(json.dumps(result, indent=2, ensure_ascii=False))
