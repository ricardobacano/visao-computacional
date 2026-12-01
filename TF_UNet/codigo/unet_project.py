"""TF U-Net: Oxford-IIIT Pet, experimento A/B e retomada por época.

Saída 0=animal, 1=fundo, 2=contorno/incerteza. Não usa API paga.
Adaptação compacta da U-Net; não reproduz exatamente a rede de 2015.
"""
from __future__ import annotations

import argparse
import copy
import csv
import hashlib
import json
import os
import random
import shutil
import sys
import tarfile
import time
import urllib.request
import zipfile
from pathlib import Path

import numpy as np
from PIL import Image, ImageEnhance, ImageOps
import torch
from torch import nn
from torch.utils.data import Dataset, DataLoader
from tqdm.auto import tqdm

CLASSES = ['animal', 'fundo', 'contorno']
PALETTE = np.array([[255, 196, 0], [38, 50, 70], [240, 75, 110]], dtype=np.uint8)
DATA_URL = 'https://www.robots.ox.ac.uk/~vgg/data/pets/'
RESOURCES = {
    'images.tar.gz': '5c4f3ee8e5d25df40f4fd59a7f44e54c',
    'annotations.tar.gz': '95a8c909bbe2e81eed6a22bccdf3f68f',
}
VERSION = 'unet-oxford-v1'


def save_json(path, obj):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + '.tmp')
    temp.write_text(json.dumps(obj, indent=2, ensure_ascii=False, allow_nan=False))
    os.replace(temp, path)


def save_csv(path, rows):
    path = Path(path)
    if not rows:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + '.tmp')
    with temp.open('w', newline='') as out:
        writer = csv.DictWriter(out, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    os.replace(temp, path)


def digest(path, algorithm='sha256'):
    h = hashlib.new(algorithm)
    with open(path, 'rb') as f:
        for block in iter(lambda: f.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def seed_all(seed):
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    if torch.cuda.is_available():
        torch.cuda.manual_seed_all(seed)
    torch.backends.cudnn.benchmark = False
    torch.backends.cudnn.deterministic = True


def fetch_archive(name, checksum, cache):
    cache.mkdir(parents=True, exist_ok=True)
    target = cache / name
    if target.exists() and digest(target, 'md5') == checksum:
        print('Download já disponível e íntegro:', name)
        return target, 'cache verificado'
    urls = [f'https://thor.robots.ox.ac.uk/datasets/pets/{name}',
            f'https://www.robots.ox.ac.uk/~vgg/data/pets/data/{name}']
    errors = []
    for url in urls:
        temp = target.with_name(name + '.part')
        try:
            req = urllib.request.Request(url, headers={'User-Agent': 'TF-UNet/1.0'})
            with urllib.request.urlopen(req, timeout=90) as response, temp.open('wb') as out:
                total = int(response.headers.get('Content-Length', 0)) or None
                with tqdm(total=total, unit='B', unit_scale=True, desc=name) as bar:
                    while True:
                        block = response.read(1024 * 1024)
                        if not block:
                            break
                        out.write(block)
                        bar.update(len(block))
            if digest(temp, 'md5') != checksum:
                raise ValueError('Checksum MD5 diferente do arquivo de referência da Torchvision.')
            os.replace(temp, target)
            return target, url
        except Exception as exc:
            temp.unlink(missing_ok=True)
            errors.append(f'{url}: {exc}')
    raise RuntimeError('Falha no download. Execute novamente a célula.\n' + '\n'.join(errors))


def extract_archive(archive, destination):
    destination = destination.resolve()
    with tarfile.open(archive) as tar:
        members = tar.getmembers()
        for member in members:
            target = (destination / member.name).resolve()
            if not target.is_relative_to(destination) or member.issym() or member.islnk():
                raise ValueError('Caminho inválido no arquivo compactado.')
            if not (member.isfile() or member.isdir()):
                raise ValueError('Tipo de arquivo não permitido no arquivo compactado.')
        # Validação explícita acima mantém compatibilidade com Python >= 3.10.
        tar.extractall(destination, members=members)


def parse_list(path, split):
    records = []
    for line in Path(path).read_text().splitlines():
        if not line.strip() or line.startswith('#'):
            continue
        identifier, breed, species, _ = line.split()
        records.append({'id': identifier, 'breed': int(breed),
                        'species': int(species), 'official_split': split})
    return records


def prepare_data(data_root, work, size=128, seed=42):
    from sklearn.model_selection import train_test_split
    data_root, work = Path(data_root), Path(work)
    data_root.mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True, exist_ok=True)
    cache = data_root / f'processed_{size}'
    manifest = cache / 'metadata.json'
    if manifest.exists():
        meta = json.loads(manifest.read_text())
        if meta['version'] != VERSION or not (cache / 'images.npy').exists() or not (cache / 'masks.npy').exists():
            raise RuntimeError('Cache processado incompleto ou incompatível; use outra pasta de dados.')
    else:
        sources = []
        for name, md5 in RESOURCES.items():
            archive, url = fetch_archive(name, md5, work / 'cache_download')
            flag = data_root / (name + '.extracted')
            if not flag.exists():
                extract_archive(archive, data_root)
                flag.write_text(md5)
            sources.append({'file': name, 'url_or_status': url, 'md5': md5})
        official_train = parse_list(data_root / 'annotations/trainval.txt', 'trainval')
        official_test = parse_list(data_root / 'annotations/test.txt', 'test')
        if set(x['id'] for x in official_train) & set(x['id'] for x in official_test):
            raise ValueError('Listas oficiais com identificadores sobrepostos.')
        images, masks, records, excluded, seen = [], [], [], [], {}
        # Priorizar o teste nas duplicatas exatas entre partições.
        for item in tqdm(official_test + official_train, desc='Conferindo fotos e máscaras'):
            image_path = data_root / 'images' / (item['id'] + '.jpg')
            mask_path = data_root / 'annotations/trimaps' / (item['id'] + '.png')
            try:
                with Image.open(image_path) as im:
                    im = im.convert('RGB')
                    im.load()
                    original_shape = im.size
                    # Hash do conteúdo decodificado também detecta codificações diferentes da mesma imagem.
                    photo_hash = hashlib.sha256(str(im.size).encode() + im.tobytes()).hexdigest()
                    x = np.asarray(im.resize((size, size), Image.Resampling.BILINEAR)).copy()
                with Image.open(mask_path) as mask:
                    mask.load()
                    raw = np.asarray(mask)
                    if mask.size != original_shape:
                        raise ValueError('Foto e máscara com dimensões diferentes.')
                    if raw.ndim != 2 or not np.isin(raw, [1, 2, 3]).all():
                        raise ValueError('Trimap fora dos rótulos 1, 2, 3.')
                    y = np.asarray(mask.resize((size, size), Image.Resampling.NEAREST), dtype=np.uint8).copy() - 1
                if photo_hash in seen:
                    excluded.append({**item, 'reason': 'imagem duplicada exata', 'duplicate_of': seen[photo_hash]})
                    continue
                seen[photo_hash] = item['id']
                images.append(x)
                masks.append(y)
                records.append({**item, 'sha256_pixels': photo_hash})
            except (OSError, ValueError) as exc:
                excluded.append({**item, 'reason': str(exc)})
        if not records:
            raise RuntimeError('Nenhum par de dados válido.')
        cache.mkdir(parents=True, exist_ok=True)
        np.save(cache / 'images.npy', np.stack(images))
        np.save(cache / 'masks.npy', np.stack(masks))
        meta = {'version': VERSION, 'size': size, 'records': records, 'excluded': excluded,
                'sources': sources, 'official_counts': {'trainval': len(official_train), 'test': len(official_test)}}
        save_json(manifest, meta)
    records = meta['records']
    trainval = [i for i, r in enumerate(records) if r['official_split'] == 'trainval']
    test = [i for i, r in enumerate(records) if r['official_split'] == 'test']
    train, val = train_test_split(trainval, test_size=.20, random_state=seed,
                                 stratify=[records[i]['breed'] for i in trainval])
    indices = {'train': sorted(train), 'val': sorted(val), 'test': test}
    lists = {k: [records[i]['id'] for i in v] for k, v in indices.items()}
    if any(set(lists[a]) & set(lists[b]) for a, b in [('train', 'val'), ('train', 'test'), ('val', 'test')]):
        raise ValueError('Vazamento entre partições.')
    fingerprint = hashlib.sha256(json.dumps({'lists': lists, 'size': size, 'records': records}, sort_keys=True).encode()).hexdigest()
    summary = {'version': VERSION, 'seed': seed, 'size': size, 'fingerprint': fingerprint,
               'counts': {k: len(v) for k, v in indices.items()}, 'ids': lists,
               'excluded': meta['excluded'], 'sources': meta['sources'], 'official_counts': meta['official_counts']}
    path = work / 'dados/splits.json'
    if path.exists() and json.loads(path.read_text()) != summary:
        raise RuntimeError('Partições existentes diferentes. Use outro nome de pasta para um novo estudo.')
    save_json(path, summary)
    save_json(work / 'dados/auditoria.json', meta)
    print('Partições efetivas:', summary['counts'], '| excluídos:', len(meta['excluded']))
    return np.load(cache / 'images.npy', mmap_mode='r'), np.load(cache / 'masks.npy', mmap_mode='r'), records, indices, fingerprint


class Pets(Dataset):
    def __init__(self, images, masks, indices, augment=False, seed=42):
        self.images, self.masks, self.indices = images, masks, list(indices)
        self.augment, self.seed, self.epoch = augment, seed, 0

    def __len__(self):
        return len(self.indices)

    def __getitem__(self, index):
        i = self.indices[index]
        image = np.array(self.images[i], copy=True)
        mask = np.array(self.masks[i], copy=True)
        if self.augment:
            rng = np.random.default_rng(np.random.SeedSequence([self.seed, self.epoch, i]))
            if rng.random() < .5:
                image, mask = image[:, ::-1].copy(), mask[:, ::-1].copy()
            im = Image.fromarray(image)
            im = ImageEnhance.Brightness(im).enhance(float(rng.uniform(.85, 1.15)))
            im = ImageEnhance.Contrast(im).enhance(float(rng.uniform(.85, 1.15)))
            image = np.asarray(im).copy()
        x = torch.from_numpy(np.ascontiguousarray(image.transpose(2, 0, 1))).float() / 255.
        return x, torch.from_numpy(np.ascontiguousarray(mask)).long()


def double_conv(cin, cout):
    return nn.Sequential(nn.Conv2d(cin, cout, 3, padding=1), nn.ReLU(inplace=True),
                         nn.Conv2d(cout, cout, 3, padding=1), nn.ReLU(inplace=True))


class UNet(nn.Module):
    def __init__(self, base=16):
        super().__init__()
        widths = [base * 2**i for i in range(5)]
        self.down = nn.ModuleList([double_conv(3 if i == 0 else widths[i-1], w) for i, w in enumerate(widths)])
        self.pool = nn.MaxPool2d(2)
        self.up = nn.ModuleList([nn.ConvTranspose2d(widths[i], widths[i-1], 2, stride=2) for i in range(4, 0, -1)])
        self.decode = nn.ModuleList([double_conv(widths[i-1] * 2, widths[i-1]) for i in range(4, 0, -1)])
        self.out = nn.Conv2d(base, 3, 1)
        for layer in self.modules():
            if isinstance(layer, (nn.Conv2d, nn.ConvTranspose2d)):
                nn.init.kaiming_normal_(layer.weight, nonlinearity='relu')
                if layer.bias is not None:
                    nn.init.zeros_(layer.bias)

    def forward(self, x):
        skips = []
        for block in self.down[:-1]:
            x = block(x)
            skips.append(x)
            x = self.pool(x)
        x = self.down[-1](x)
        for up, block, skip in zip(self.up, self.decode, reversed(skips)):
            x = up(x)
            if x.shape[-2:] != skip.shape[-2:]:
                raise ValueError('Use resolução múltipla de 16.')
            x = block(torch.cat([skip, x], dim=1))
        return self.out(x)


def confusion(target, pred):
    return torch.bincount(3 * target.reshape(-1).long() + pred.reshape(-1).long(), minlength=9).reshape(3, 3)


def metrics(cm):
    cm = np.asarray(cm, dtype=np.float64)
    tp, real, predicted = np.diag(cm), cm.sum(1), cm.sum(0)
    union = real + predicted - tp
    iou = np.divide(tp, union, out=np.full(3, np.nan), where=union > 0)
    dice = np.divide(2 * tp, real + predicted, out=np.full(3, np.nan), where=real + predicted > 0)
    def clean(v):
        return float(v) if np.isfinite(v) else None
    return {'iou_animal': clean(iou[0]), 'dice_animal': clean(dice[0]),
            'miou': clean(np.nanmean(iou)), 'pixel_accuracy': clean(tp.sum() / max(1, cm.sum())),
            'iou_por_classe': {k: clean(iou[i]) for i, k in enumerate(CLASSES)},
            'confusion_matrix': cm.astype(int).tolist()}


def run_epoch(model, loader, device, optimizer=None, scaler=None):
    training = optimizer is not None
    model.train(training)
    cm = torch.zeros((3, 3), dtype=torch.int64, device=device)
    total_loss, total = 0., 0
    with torch.set_grad_enabled(training):
        for x, y in tqdm(loader, desc='Treino' if training else 'Validação', leave=False):
            x, y = x.to(device, non_blocking=True), y.to(device, non_blocking=True)
            if training:
                optimizer.zero_grad(set_to_none=True)
            with torch.autocast(device_type=device.type, enabled=device.type == 'cuda'):
                logits = model(x)
                loss = nn.functional.cross_entropy(logits, y)
            if not torch.isfinite(loss):
                raise RuntimeError('Loss não finita: interrompendo para não salvar um treino inválido.')
            if training:
                scaler.scale(loss).backward()
                scaler.step(optimizer)
                scaler.update()
            cm += confusion(y, logits.argmax(1))
            total_loss += float(loss.detach()) * y.numel()
            total += y.numel()
    result = metrics(cm.cpu().numpy())
    result['loss'] = total_loss / max(1, total)
    return result


def atomic_torch_save(obj, path):
    path = Path(path)
    temp = path.with_name(path.name + '.tmp')
    torch.save(obj, temp)
    os.replace(temp, path)


def load_own_checkpoint(path, map_location='cpu'):
    # Somente checkpoints gerados por este projeto, nunca arquivos desconhecidos.
    return torch.load(path, map_location=map_location, weights_only=True)


def get_device(allow_cpu=False):
    if torch.cuda.is_available():
        return torch.device('cuda')
    if not allow_cpu:
        raise RuntimeError('GPU não encontrada. No Colab: Ambiente de execução > Alterar tipo de ambiente de execução > GPU.')
    return torch.device('cpu')


def make_loader(dataset, batch, shuffle=False, seed=42):
    # num_workers=0: retomada e aleatoriedade independentes de processos auxiliares.
    generator = torch.Generator().manual_seed(seed)
    return DataLoader(dataset, batch_size=batch, shuffle=shuffle, num_workers=0,
                      pin_memory=torch.cuda.is_available(), generator=generator)


def train_one(images, masks, indices, fingerprint, work, name, cfg, allow_cpu=False):
    device = get_device(allow_cpu)
    folder = Path(work) / 'experimentos' / name
    folder.mkdir(parents=True, exist_ok=True)
    seed_all(cfg['seed'])
    model = UNet(cfg['base']).to(device)
    optimizer = torch.optim.Adam(model.parameters(), lr=cfg['lr'])
    scaler = torch.amp.GradScaler(device.type, enabled=device.type == 'cuda')
    config = dict(cfg, name=name, fingerprint=fingerprint, version=VERSION, code_sha256=digest(__file__))
    old_config = folder / 'config.json'
    if old_config.exists() and json.loads(old_config.read_text()) != config:
        raise RuntimeError('Configuração diferente de uma execução salva. Use uma nova pasta de estudo.')
    save_json(old_config, config)
    history, best, stale, start = [], -1., 0, 0
    last = folder / 'last.pt'
    if last.exists():
        state = load_own_checkpoint(last)
        if state['config'] != config:
            raise RuntimeError('Checkpoint de outra configuração.')
        model.load_state_dict(state['model'])
        optimizer.load_state_dict(state['optimizer'])
        scaler.load_state_dict(state['scaler'])
        history, best, stale, start = state['history'], state['best'], state['stale'], state['epoch'] + 1
        torch.set_rng_state(state['torch_rng'])
        if device.type == 'cuda' and state['cuda_rng']:
            torch.cuda.set_rng_state_all(state['cuda_rng'])
        print(f'{name}: retomando após época {start}.')
    if start >= cfg['epochs'] or stale >= cfg['patience']:
        print(name, 'já terminou; resultados preservados.')
        return history
    train_ds = Pets(images, masks, indices['train'], cfg['augment'], cfg['seed'])
    val_loader = make_loader(Pets(images, masks, indices['val']), cfg['batch'])
    print(name, '| GPU:', torch.cuda.get_device_name() if device.type == 'cuda' else 'CPU',
          '| parâmetros:', sum(p.numel() for p in model.parameters()))
    for epoch in range(start, cfg['epochs']):
        t0 = time.perf_counter()
        train_ds.epoch = epoch
        loader = make_loader(train_ds, cfg['batch'], True, cfg['seed'] + epoch)
        tr = run_epoch(model, loader, device, optimizer, scaler)
        val = run_epoch(model, val_loader, device)
        row = {'epoch': epoch + 1, 'train_loss': tr['loss'], 'val_loss': val['loss'],
               'train_miou': tr['miou'], 'val_miou': val['miou'],
               'val_iou_animal': val['iou_animal'], 'seconds': time.perf_counter() - t0}
        history.append(row)
        improved = val['miou'] > best
        if improved:
            best, stale = val['miou'], 0
            atomic_torch_save({'model': model.state_dict(), 'config': config,
                               'epoch': epoch + 1, 'val_metrics': val}, folder / 'best.pt')
        else:
            stale += 1
        state = {'model': model.state_dict(), 'optimizer': optimizer.state_dict(),
                 'scaler': scaler.state_dict(), 'config': config, 'epoch': epoch,
                 'history': history, 'best': best, 'stale': stale,
                 'torch_rng': torch.get_rng_state(),
                 'cuda_rng': torch.cuda.get_rng_state_all() if device.type == 'cuda' else []}
        atomic_torch_save(state, last)
        save_csv(folder / 'history.csv', history)
        print(f"{name} | época {epoch+1}/{cfg['epochs']} | loss {tr['loss']:.4f} | "
              f"val mIoU {val['miou']:.4f} | val IoU animal {val['iou_animal']:.4f} | "
              f"{row['seconds']:.1f}s | checkpoint salvo", flush=True)
        if stale >= cfg['patience']:
            print('Parada antecipada: sem melhora na validação.')
            break
    return history


def plot_curves(folder):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    with (folder / 'history.csv').open() as f:
        rows = list(csv.DictReader(f))
    epochs = [int(x['epoch']) for x in rows]
    fig, axs = plt.subplots(1, 2, figsize=(11, 4))
    for ax, keys, title in [(axs[0], ['train_loss', 'val_loss'], 'Entropia cruzada'),
                            (axs[1], ['train_miou', 'val_miou'], 'IoU média — três regiões')]:
        for key in keys:
            ax.plot(epochs, [float(r[key]) for r in rows], label=key)
        ax.set(xlabel='Época', title=title)
        ax.legend()
        ax.grid(alpha=.2)
    fig.tight_layout()
    fig.savefig(folder / 'curvas.png', dpi=180)
    plt.close(fig)


def show_panel(model, images, masks, indices, records, device, path, labels):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    fig, axes = plt.subplots(len(indices), 4, figsize=(12, 3 * len(indices)), squeeze=False)
    for row, (i, label) in enumerate(zip(indices, labels)):
        x = torch.from_numpy(np.array(images[i]).transpose(2, 0, 1).copy()).float().unsqueeze(0).to(device) / 255.
        with torch.no_grad():
            pred = model(x).argmax(1)[0].cpu().numpy()
        overlay = (np.asarray(images[i]) * .60 + PALETTE[pred] * .40).astype(np.uint8)
        contents = [images[i], PALETTE[masks[i]], PALETTE[pred], overlay]
        for col, (arr, title) in enumerate(zip(contents, ['Foto', 'Trimap real', 'Previsão', 'Sobreposição'])):
            axes[row, col].imshow(arr)
            axes[row, col].set_title(f'{title}\n{label}: {records[i]["id"]}' if col == 0 else title, fontsize=9)
            axes[row, col].axis('off')
    fig.suptitle('Amarelo: animal | azul: fundo | rosa: contorno/incerteza', fontsize=12)
    fig.tight_layout()
    fig.savefig(path, dpi=150)
    plt.close(fig)


def evaluate_one(images, masks, records, indices, fingerprint, work, name, batch=32, allow_cpu=False):
    device = get_device(allow_cpu)
    folder = Path(work) / 'experimentos' / name
    checkpoint = load_own_checkpoint(folder / 'best.pt')
    if checkpoint['config']['fingerprint'] != fingerprint:
        raise RuntimeError('Checkpoint e dados não correspondem.')
    model = UNet(checkpoint['config']['base']).to(device)
    model.load_state_dict(checkpoint['model'])
    model.eval()
    loader = make_loader(Pets(images, masks, indices['test']), batch)
    cm = torch.zeros((3, 3), dtype=torch.int64, device=device)
    rows, offset = [], 0
    t0 = time.perf_counter()
    with torch.no_grad():
        for x, y in tqdm(loader, desc=f'Teste final — {name}'):
            x, y = x.to(device), y.to(device)
            pred = model(x).argmax(1)
            cm += confusion(y, pred)
            for j in range(len(x)):
                i = indices['test'][offset + j]
                m = metrics(confusion(y[j], pred[j]).cpu().numpy())
                rows.append({'id': records[i]['id'], 'index': i, 'iou_animal': m['iou_animal'], 'dice_animal': m['dice_animal']})
            offset += len(x)
    result = metrics(cm.cpu().numpy())
    result.update({'experiment': name, 'best_epoch': checkpoint['epoch'], 'test_images': len(rows),
                   'evaluation_seconds': time.perf_counter() - t0, 'config': checkpoint['config']})
    save_json(folder / 'metrics_test.json', result)
    save_csv(folder / 'per_image.csv', rows)
    plot_curves(folder)
    ranked = sorted([r for r in rows if r['iou_animal'] is not None], key=lambda r: (r['iou_animal'], r['id']))
    chosen = [ranked[0], ranked[len(ranked)//2], ranked[-1]]
    show_panel(model, images, masks, [r['index'] for r in chosen], records, device,
               folder / 'exemplos_por_desempenho.png', ['Menor IoU', 'IoU mediana', 'Maior IoU'])
    fixed = indices['test'][:3]
    show_panel(model, images, masks, fixed, records, device, folder / 'exemplos_fixos.png', ['Fixo'] * len(fixed))
    save_json(folder / 'selecao_exemplos.json', {'rule': 'mínimo, mediana superior e máximo de IoU animal; desempate por ID',
               'ranked_ids': [r['id'] for r in chosen], 'fixed_ids': [records[i]['id'] for i in fixed]})
    return result


def preview_data(images, masks, indices, records, work):
    import matplotlib.pyplot as plt
    fig, axes = plt.subplots(3, 2, figsize=(7, 9))
    for row, i in enumerate(indices['train'][:3]):
        axes[row, 0].imshow(images[i])
        axes[row, 0].set_title(records[i]['id'])
        axes[row, 1].imshow(PALETTE[masks[i]])
        axes[row, 1].set_title('Animal / fundo / contorno')
        for ax in axes[row]:
            ax.axis('off')
    fig.tight_layout()
    path = Path(work) / 'dados/amostras.png'
    fig.savefig(path, dpi=130)
    plt.close(fig)
    return path


def export_results(work, destination):
    work, destination = Path(work), Path(destination)
    required = [work / 'experimentos' / n / 'metrics_test.json' for n in ['A_sem_aumento', 'B_com_aumento']]
    missing = [str(p) for p in required if not p.exists()]
    if missing:
        raise RuntimeError('Avaliação final ainda não concluída: ' + ', '.join(missing))
    destination.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(destination, 'w', compression=zipfile.ZIP_DEFLATED) as z:
        for path in sorted(work.rglob('*')):
            if not path.is_file() or 'cache_download' in path.relative_to(work).parts or path.name.endswith(('.tmp', '.part')):
                continue
            if path.resolve() == destination.resolve():
                continue
            z.write(path, path.relative_to(work))
    print('Arquivo pronto:', destination, f'({destination.stat().st_size / 1e6:.1f} MB)')
    return destination


def environment():
    import platform
    return {'python': sys.version, 'platform': platform.platform(), 'torch': str(torch.__version__),
            'numpy': np.__version__, 'cuda': torch.version.cuda,
            'gpu': torch.cuda.get_device_name() if torch.cuda.is_available() else None,
            'class_mapping': {str(i): c for i, c in enumerate(CLASSES)},
            'note': 'Resultados dependem de hardware/versões; retomada garantida em limites de época, não de minibatch.'}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['prepare', 'train', 'evaluate', 'export'])
    parser.add_argument('--work', required=True)
    parser.add_argument('--data', default='/content/tf_unet_data')
    parser.add_argument('--size', type=int, default=128)
    parser.add_argument('--epochs', type=int, default=50)
    parser.add_argument('--batch', type=int, default=32)
    parser.add_argument('--base', type=int, default=16)
    parser.add_argument('--seed', type=int, default=42)
    parser.add_argument('--patience', type=int, default=8)
    parser.add_argument('--allow-cpu', action='store_true')
    args = parser.parse_args()
    work = Path(args.work)
    if args.action == 'export':
        export_results(work, work / 'resultados_unet.zip')
        return
    images, masks, records, indices, fingerprint = prepare_data(args.data, work, args.size, args.seed)
    if args.action == 'prepare':
        preview_data(images, masks, indices, records, work)
    elif args.action == 'train':
        save_json(work / 'ambiente.json', environment())
        for name, aug in [('A_sem_aumento', False), ('B_com_aumento', True)]:
            cfg = {'size': args.size, 'base': args.base, 'batch': args.batch, 'seed': args.seed,
                   'epochs': args.epochs, 'patience': args.patience, 'lr': .001, 'augment': aug}
            train_one(images, masks, indices, fingerprint, work, name, cfg, args.allow_cpu)
    elif args.action == 'evaluate':
        results = []
        for name in ['A_sem_aumento', 'B_com_aumento']:
            results.append(evaluate_one(images, masks, records, indices, fingerprint, work, name, args.batch, args.allow_cpu))
        table = [{k: r[k] for k in ['experiment', 'best_epoch', 'iou_animal', 'dice_animal', 'miou', 'pixel_accuracy', 'test_images']} for r in results]
        save_csv(work / 'comparacao.csv', table)
        print(json.dumps(table, indent=2))


if __name__ == '__main__':
    main()
