"""Verifica os registros deste pacote, sem PyTorch, treinamento ou inferência."""
import argparse
import json
from pathlib import Path
import tempfile
import zipfile

from verificar_resultados import audit


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument('--output', type=Path, help='JSON opcional com o resultado da conferência.')
    args = parser.parse_args()
    root = args.root.resolve()
    required = ['codigo/unet_project.py', 'dados/splits.json', 'dados/auditoria.json']
    for experiment in ['A_sem_aumento', 'B_com_aumento']:
        required.extend('experimentos/' + experiment + '/' + name for name in
                        ['config.json', 'metrics_test.json', 'per_image.csv', 'history.csv'])
    with tempfile.TemporaryDirectory(prefix='auditoria_unet_') as temp:
        archive = Path(temp) / 'registros.zip'
        with zipfile.ZipFile(archive, 'w', compression=zipfile.ZIP_DEFLATED) as handle:
            for relative in required:
                handle.write(root / relative, relative)
        result = audit(archive, root / 'notebooks/TF_UNet_Colab.ipynb')
    text = json.dumps(result, ensure_ascii=False, indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text + '\n')
    print(text)


if __name__ == '__main__':
    main()
