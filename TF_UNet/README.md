# Segmentação de animais com U-Net no Oxford-IIIT Pet

Trabalho final de Visão Computacional — Universidade Federal do Paraná.

**Autores:** Gabriel Augusto Fabri Soltovski e Ricardo Quer do Nascimento Filho.

Compara uma U-Net compacta treinada do zero em duas condições: **A**, sem aumento de dados, e **B**, com espelhamento horizontal e variações de brilho e contraste. A rede classifica cada pixel como animal, fundo ou contorno/incerteza.

## Executar no Google Colab

1. Abra [Google Colab](https://colab.research.google.com/).
2. Use **Arquivo → Abrir notebook → Upload** e selecione `notebooks/TF_UNet_Colab.ipynb`. Também é possível usar a aba GitHub depois de publicar este projeto.
3. Salve uma cópia no Drive e selecione **Ambiente de execução → Alterar tipo de ambiente de execução → GPU**. Uma T4 atende ao notebook.
4. Execute as células na ordem. Autorize a conexão do Drive quando solicitado.
5. O notebook baixa a base automaticamente, confere os dados, treina A/B e exporta os resultados. Não é necessário ter GPU NVIDIA no computador pessoal ou baixar as imagens no PC.

O código completo está incorporado no notebook. Não é necessário enviar o script `.py` ao Colab. Os resultados de uma nova execução ficam em `Meu Drive/TF_UNet_Oxford_v1/`. Para retomar, mantenha os parâmetros e a mesma pasta. Para um novo estudo, use outra `PASTA_ESTUDO`.

O notebook é uma cópia sem saídas, pronta para reprodução. Os resultados da execução usada no artigo estão incluídos neste repositório, em arquivos separados.

## Conteúdo

| Caminho | Conteúdo |
| --- | --- |
| `codigo/unet_project.py` | Implementação original: download, preparo, U-Net, treinamento, avaliação e exportação |
| `notebooks/TF_UNet_Colab.ipynb` | Roteiro completo para Colab, com código incorporado |
| `requirements.txt` | Dependências diretas para execução fora do Colab |
| `codigo/requirements_ambiente.txt` | Registro completo de `pip freeze` da sessão original; não é uma lista mínima para instalação |
| `dados/splits.json` | IDs de treino, validação e teste, contagens e impressão digital dos dados |
| `dados/auditoria.json` | Registros de integridade, hashes e origem dos arquivos |
| `experimentos/A_sem_aumento/` | Configuração, histórico, métricas, resultados por imagem, figuras e `best.pt` de A |
| `experimentos/B_com_aumento/` | Os mesmos arquivos para B |
| `comparacao.csv` | Comparação das métricas dos dois experimentos |
| `ambientes/` | Ambiente registrado na sessão original |
| `auditoria/` | Scripts e registros de conferência documental, numérica e das máscaras |
| `figuras_artigo/` | Curvas e exemplos usados no artigo |
| `documentacao/` | Diagrama da arquitetura compacta implementada |

Os arquivos brutos da base e os checkpoints `last.pt` para retomada não acompanham este pacote. Os **dois melhores checkpoints `best.pt` estão incluídos**. O download automático permite reconstruir os dados. Não foram alterados o código científico, as configurações ou os resultados exportados.

## Base e protocolo

- **Base:** [Oxford-IIIT Pet](https://www.robots.ox.ac.uk/~vgg/data/pets/), de Parkhi et al. (2012). A página oficial informa os termos de uso e disponibiliza fotos e anotações.
- **Partições:** 2.944 imagens de treino, 736 de validação e 3.669 de teste. O teste oficial foi preservado; a validação foi retirada de `trainval`, com estratificação por raça e semente 42.
- **Entrada:** fotos RGB 128 × 128, normalizadas para [0, 1]; máscaras redimensionadas com vizinho mais próximo.
- **Saída:** rótulos originais {1, 2, 3} remapeados para {0, 1, 2}: animal, fundo e contorno/incerteza.
- **Rede:** quatro reduções por max-pooling, canais 16/32/64/128/256, convoluções com padding e sem encoder pré-treinado. É uma adaptação compacta da U-Net, não uma reprodução exata da rede de 2015.
- **Treino:** Adam, taxa 0,001, entropia cruzada, batch 32, até 50 épocas e paciência 8. A seleção usa a maior mIoU de validação.
- **Condição B:** espelhamento horizontal pareado entre foto e máscara, com probabilidade 0,5; brilho e contraste entre 0,85 e 1,15 somente na foto.
- **Ambiente exportado:** Python 3.13.16, PyTorch 2.14.1+cu130, CUDA 13.0 e Tesla T4. Consulte `ambientes/` para o registro original.

## Resultados da execução usada no artigo

Métricas globais calculadas pela matriz de confusão acumulada nos pixels das 3.669 imagens de teste, na resolução processada. Os JSONs armazenam proporções entre 0 e 1; a tabela apresenta porcentagens.

| Medida | A: sem aumento | B: com aumento |
| --- | ---: | ---: |
| IoU de animal (%) | 74,05 | 76,58 |
| Dice de animal (%) | 85,09 | 86,74 |
| IoU de fundo (%) | 85,42 | 86,89 |
| IoU de contorno (%) | 40,96 | 44,59 |
| mIoU (%) | 66,81 | 69,35 |
| Acurácia de pixels (%) | 86,06 | 87,44 |
| Épocas executadas | 31 | 50 |
| Melhor época | 23 | 47 |

B apresentou ganho de **2,53 pontos percentuais** em IoU de animal. Na comparação por imagem, B foi melhor em 2.333 casos, empatou em 8 e foi pior em 1.328.

![Curvas de treinamento e validação](figuras_artigo/curvas_comparativas.png)

![Exemplos de segmentação e problema de anotação](figuras_artigo/segmentacoes.png)

### Limitações

O estudo usa uma semente por condição, uma base e resolução reduzida; não foram realizados testes estatísticos. A e B usam a mesma regra de seleção, mas números distintos de épocas. Os resultados descrevem esta execução e não estabelecem superioridade geral do aumento de dados.

Uma auditoria posterior encontrou **14 máscaras oficiais inteiramente de fundo**: 7 no treino e 7 no teste. Esses casos foram mantidos nas partições e métricas originais. Em `Egyptian_Mau_20`, há um gato visível, mas a referência é toda de fundo; a IoU zero desse exemplo deve ser interpretada junto à anotação. Consulte `auditoria/mascaras_sem_animal.json`.

## Conferir os resultados sem GPU

Na pasta deste projeto, com Python 3.10 ou superior, execute:

```bash
python auditoria/verificar_pacote.py
```

Essa conferência usa somente a biblioteca padrão. Verifica a igualdade entre o código do notebook e o script, as partições, os hashes registrados, as configurações, as métricas recalculadas das matrizes de confusão, a melhor época e a comparação por imagem. O resultado esperado contém `"status": "passed"`.

Ela não refaz treinamento ou inferência, não carrega os pesos e não comprova toda a sessão remota. Para repetir a inspeção das máscaras, depois de obter o arquivo oficial de anotações:

```bash
python auditoria/auditar_mascaras.py annotations.tar.gz dados/splits.json --output mascaras_reconferidas.json
```

Esse segundo script usa NumPy e Pillow e não altera os resultados.

## Executar o script fora do notebook

Requer Python 3.10 ou superior e uma instalação de PyTorch compatível com a GPU. O caminho recomendado para este trabalho é o Colab. Para instalar as dependências diretas em um ambiente próprio:

```bash
python -m pip install -r requirements.txt
```

Execute os comandos a partir desta pasta, usando **uma nova pasta de saída**, para preservar os resultados originais:

```bash
python codigo/unet_project.py prepare --work nova_execucao --data data_local
python codigo/unet_project.py train --work nova_execucao --data data_local
python codigo/unet_project.py evaluate --work nova_execucao --data data_local
python codigo/unet_project.py export --work nova_execucao
```

Os parâmetros padrão correspondem ao protocolo descrito. Treino e avaliação exigem GPU por padrão; `--allow-cpu` existe para verificações pequenas. Uma nova execução pode apresentar diferenças numéricas conforme hardware e versões.

Para reavaliar especificamente os checkpoints fornecidos, execute **em uma cópia desta pasta** (o comando regrava métricas e figuras nessa cópia):

```bash
python codigo/unet_project.py evaluate --work . --data data_local
```

O script reconstrói a base e verifica sua correspondência com os checkpoints. Esse procedimento requer as dependências e GPU; é diferente da auditoria numérica sem GPU acima.

## Subir no GitHub

1. Extraia `TF_UNet_GitHub.zip`. Ele contém a pasta `TF_UNet`.
2. No repositório escolhido, use **Add file → Upload files** e envie a pasta extraída. Se o repositório for exclusivo deste trabalho, você pode enviar o conteúdo de `TF_UNet` diretamente à raiz.
3. Confirme o envio e abra o README, o notebook e as pastas de resultados para conferir a publicação.
4. Copie o endereço da pasta ou do repositório contendo este trabalho. Esse é o link a inserir no artigo antes de recompilar o PDF final.

Envie os arquivos extraídos, não apenas o ZIP. Para envio por Git, a pasta contém `.gitignore`; preserve esse arquivo. Não é necessário publicar as imagens brutas da base.

## Referências

- Ronneberger, O.; Fischer, P.; Brox, T. **U-Net: Convolutional Networks for Biomedical Image Segmentation.** MICCAI, 2015. [Artigo](https://arxiv.org/abs/1505.04597).
- Parkhi, O. M. et al. **Cats and Dogs.** CVPR, 2012. [Base e publicação](https://www.robots.ox.ac.uk/~vgg/data/pets/).
- Kingma, D. P.; Ba, J. **Adam: A Method for Stochastic Optimization.** ICLR, 2015. [Artigo](https://arxiv.org/abs/1412.6980).

As fotos e anotações pertencem à base citada; o uso e a redistribuição devem observar os termos de seus responsáveis.
