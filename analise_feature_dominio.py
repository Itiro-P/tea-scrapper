#!/usr/bin/env python3
"""
Relações entre funcionalidades e grupos de neurodivergência (TEA, TDAH, ...).

Uso:
    python analise_feature_dominio.py DIRETORIO

O diretório deve conter foda-model.json, feature-cluster-map.csv e
feature-clusters.csv. Os resultados vão para DIRETORIO/resultados/
(ou outro caminho, com --saida).

Dependências: pandas, numpy, scipy, matplotlib
"""
import argparse
import collections
import json
import os

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from scipy.cluster.hierarchy import leaves_list, linkage
from scipy.stats import fisher_exact

MIN_APPS_GRUPO = 10      # grupos menores que isso ficam fora dos testes (AHSD, Tourette)
MIN_APPS_CLUSTER = 3     # clusters com menos apps que isso são ignorados no perfil
ORDEM_COLUNAS = ["TDAH", "TEA", "DISLEXIA", "TDL", "TDC", "DISGRAFIA", "DISCALCULIA", "DI"]


# --------------------------------------------------------------------------
# 1) Reconstruir app -> grupos e app -> features a partir do foda-model.json
# --------------------------------------------------------------------------
def carregar_apps(modelo):
    """
    O JSON não tem uma tabela app->grupo pronta. Cada feature traz:
      - groups: quantos apps dela pertencem a cada grupo
      - examples: até 3 apps (appId) que a têm
    Truque: se a feature aparece em UM só app, o conjunto de chaves de `groups`
    é exatamente o conjunto de grupos desse app. Features com vários apps
    servem de fallback (interseção dos grupos de todas as features do app).
    """
    app_grupos = {}
    app_feats = collections.defaultdict(set)   # app -> {(feature_id, categoria)}
    multi = []                                 # (apps, grupos) de features com >1 app

    for cat in modelo["feature_model"]:
        for f in cat["features"]:
            apps = [e["appId"] for e in f["examples"]]
            for a in apps:
                app_feats[a].add((f["id"], cat["name"]))
            if f["observed_apps_including_incomplete"] == 1:
                app_grupos[apps[0]] = frozenset(f["groups"])
            else:
                multi.append((apps, frozenset(f["groups"])))

    for a in app_feats:                         # apps sem feature "exclusiva"
        if a not in app_grupos:
            cands = [g for apps, g in multi if a in apps]
            app_grupos[a] = frozenset.intersection(*cands) if cands else frozenset()
    return app_grupos, app_feats


def matriz_binaria(linhas, colunas, pares):
    """DataFrame 0/1 (apps x colunas) a partir de pares (app, coluna)."""
    m = pd.DataFrame(0, index=linhas, columns=colunas)
    for app, col in pares:
        if col in m.columns:
            m.loc[app, col] = 1
    return m


# --------------------------------------------------------------------------
# 2) Estatística: % no grupo, lift, Fisher exato, correção BH
# --------------------------------------------------------------------------
def bh(p):
    """Benjamini-Hochberg: controla a taxa de falsas descobertas (q-valor)."""
    p = np.asarray(p)
    n = len(p)
    ordem = np.argsort(p)
    q = p[ordem] * n / np.arange(1, n + 1)
    q = np.minimum.accumulate(q[::-1])[::-1]     # garante monotonicidade
    out = np.empty(n)
    out[ordem] = np.minimum(q, 1)
    return out


def tabela_associacao(X, G):
    """
    X: apps x itens (0/1)   G: apps x grupos (0/1)
    Para cada (item, grupo):
        pct_do_grupo = P(item | grupo)
        lift         = P(item | grupo) / P(item)    (>1: mais comum no grupo que no geral)
        Fisher       = tabela 2x2  [tem item / não tem] x [no grupo / fora]
    Atenção: lift de um grupo grande é limitado por 1 / (n_grupo / N).
    """
    N = len(X)
    linhas = []
    for item in X.columns:
        n_item = int(X[item].sum())
        for g in G.columns:
            n_g = int(G[g].sum())
            ambos = int(((X[item] == 1) & (G[g] == 1)).sum())
            p_item = n_item / N
            p_item_g = ambos / n_g
            tab = [[ambos, n_g - ambos],
                   [n_item - ambos, N - n_g - n_item + ambos]]
            _, p = fisher_exact(tab)
            linhas.append(dict(item=item, grupo=g, n_item=n_item, n_grupo=n_g, n_ambos=ambos,
                               pct_do_grupo=round(100 * p_item_g, 1),
                               pct_geral=round(100 * p_item, 1),
                               lift=round(p_item_g / p_item, 2), p=p))
    t = pd.DataFrame(linhas)
    t["q_fdr"] = bh(t["p"])
    return t


# --------------------------------------------------------------------------
# 3) Mapa de calor categoria x grupo
# --------------------------------------------------------------------------
def heatmap(t, caminho):
    piv = lambda col: t.pivot(index="item", columns="grupo", values=col)
    lift, pct, q = piv("lift"), piv("pct_do_grupo"), piv("q_fdr")
    cols = [c for c in ORDEM_COLUNAS if c in lift.columns]
    ordem = leaves_list(linkage(np.log2(lift[cols].clip(lower=.1)), "average"))  # agrupa perfis parecidos
    lift, pct, q = (m.iloc[ordem][cols] for m in (lift, pct, q))
    n_grupo = t.drop_duplicates("grupo").set_index("grupo")["n_grupo"]

    L = np.log2(lift.clip(lower=.125, upper=8).values)
    fig, ax = plt.subplots(figsize=(11, 7))
    im = ax.imshow(L, cmap="RdBu_r", vmin=-3, vmax=3, aspect="auto")
    ax.set_xticks(range(len(cols)))
    ax.set_xticklabels([f"{c}\n(n={n_grupo[c]})" for c in cols], fontsize=9)
    ax.set_yticks(range(len(lift)))
    ax.set_yticklabels(lift.index, fontsize=9)
    for i in range(L.shape[0]):
        for j in range(L.shape[1]):
            estrela = "*" if q.values[i, j] < .05 else ""
            ax.text(j, i, f"{pct.values[i, j]:.0f}%{estrela}\nx{lift.values[i, j]:.1f}",
                    ha="center", va="center", fontsize=7.5,
                    color="white" if abs(L[i, j]) > 1.8 else "black")
    cb = plt.colorbar(im, ax=ax, fraction=.03)
    cb.set_label("lift (log2): azul = menos que o esperado, vermelho = mais")
    cb.set_ticks([-3, -2, -1, 0, 1, 2, 3])
    cb.set_ticklabels(["1/8", "1/4", "1/2", "1", "2", "4", "8"])
    ax.set_title("Categoria de funcionalidade × grupo de neurodivergência\n"
                 "(% dos apps do grupo com a categoria, e lift; * = q<0,05 por Fisher + BH)")
    plt.tight_layout()
    plt.savefig(caminho, dpi=160)
    plt.close()


# --------------------------------------------------------------------------
# 4) Programa principal
# --------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("diretorio", nargs="?", default=".",
                    help="pasta com foda-model.json, feature-cluster-map.csv e feature-clusters.csv")
    ap.add_argument("--saida", default=None,
                    help="pasta de saída (padrão: DIRETORIO/resultados)")
    a = ap.parse_args()
    a.saida = a.saida or os.path.join(a.diretorio, "resultados")
    os.makedirs(a.saida, exist_ok=True)

    modelo = json.load(open(os.path.join(a.diretorio, "foda-model.json"), encoding="utf-8"))
    mapa = pd.read_csv(os.path.join(a.diretorio, "feature-cluster-map.csv"), encoding="utf-8-sig")
    clus = pd.read_csv(os.path.join(a.diretorio, "feature-clusters.csv"), encoding="utf-8-sig")
    feat2cluster = dict(zip(mapa.feature_id, mapa.cluster_id))
    nome_cluster = dict(zip(clus.cluster_id, clus.nome_canonico))

    app_grupos, app_feats = carregar_apps(modelo)
    apps = sorted(app_feats)
    print(f"{len(apps)} apps com features | {sum(len(g) > 1 for g in app_grupos.values())} com >1 grupo")

    # matrizes apps x grupos / categorias / clusters (0 ou 1)
    grupos = sorted({g for s in app_grupos.values() for g in s})
    G = matriz_binaria(apps, grupos, ((x, g) for x in apps for g in app_grupos[x]))
    G = G.loc[:, G.sum() >= MIN_APPS_GRUPO]
    print("Grupos analisados:", dict(G.sum()))

    categorias = sorted({c for x in apps for _, c in app_feats[x]} - {"Outros / revisar"})
    C = matriz_binaria(apps, categorias, ((x, c) for x in apps for _, c in app_feats[x]))

    ids_cluster = sorted({feat2cluster[fid] for x in apps for fid, _ in app_feats[x] if fid in feat2cluster})
    K = matriz_binaria(apps, ids_cluster,
                       ((x, feat2cluster[fid]) for x in apps for fid, _ in app_feats[x] if fid in feat2cluster))
    K.columns = [f"{c} | {nome_cluster.get(c, c)}" for c in K.columns]

    # (a) categoria x grupo -> tabela + heatmap
    t_cat = tabela_associacao(C, G)
    t_cat.to_csv(f"{a.saida}/categoria_x_grupo.csv", index=False, encoding="utf-8-sig")
    heatmap(t_cat, f"{a.saida}/heatmap_categoria_grupo.png")
    print(f"Categorias x grupos significativos (q<0,05): {(t_cat.q_fdr < .05).sum()} de {len(t_cat)}")

    # (b) clusters finos: poucos apps por cluster -> só perfil descritivo
    Kf = K.loc[:, K.sum() >= MIN_APPS_CLUSTER]
    linhas = []
    for c in Kf.columns:
        n = int(Kf[c].sum())
        r = {"cluster": c, "n_apps": n}
        lifts = {}
        for g in G.columns:
            r[g] = int(((Kf[c] == 1) & (G[g] == 1)).sum())
            lifts[g] = (r[g] / G[g].sum()) / (n / len(apps))
        topo = max(lifts, key=lifts.get)
        r.update(grupo_maior_lift=topo, lift_max=round(lifts[topo], 2), n_no_grupo=r[topo])
        linhas.append(r)
    perfil = pd.DataFrame(linhas).sort_values("n_apps", ascending=False)
    perfil.to_csv(f"{a.saida}/clusters_perfil.csv", index=False, encoding="utf-8-sig")
    print(f"Clusters com >= {MIN_APPS_CLUSTER} apps: {len(perfil)} de {K.shape[1]}")
    print(f"Arquivos salvos em {a.saida}/")


if __name__ == "__main__":
    main()