#!/usr/bin/env python3
"""Agrupa features quase duplicadas (sinônimos de redação) em clusters canônicos, sem LLM.

Entrada : foda-model.json (feature_model) e, opcionalmente, app-feature-matrix.csv.
Saída   : feature-clusters.csv, feature-cluster-map.csv, feature-clusters-resumo.json

Método (determinístico e auditável):
  1. normaliza o nome (caixa, acentos, pontuação, stopwords, plural);
  2. troca o verbo inicial pelo seu grupo de sinônimos (Dividir/Quebrar/Decompor -> dividir);
  3. descarta modificadores que não mudam a capacidade (pequenas, menores, adaptado, TDAH...);
  4. agrupa por "leader clustering": as features mais frequentes viram líderes, e cada
     feature entra no primeiro líder com Jaccard >= limiar (não há encadeamento A~B~C).

Os dicionários SINONIMOS_VERBO e MODIFICADORES são para você ajustar. Nada aqui valida o
significado: os clusters são PROPOSTAS para revisão, como as do estágio de estrutura.
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

STOP = {
    "de", "do", "da", "dos", "das", "e", "em", "com", "para", "por", "a", "o", "as", "os",
    "na", "no", "nas", "nos", "ao", "aos", "um", "uma", "via", "ou", "que", "se", "mais", "sem",
}

SINONIMOS_VERBO = {
    "dividir": {"dividir", "quebrar", "decompor", "fragmentar", "segmentar", "separar"},
    "exibir": {"exibir", "visualizar", "mostrar", "apresentar", "ver"},
    "usar": {"usar", "utilizar", "empregar"},
    "treinar": {"treinar", "praticar", "exercitar"},
    "executar": {"executar", "realizar", "fazer"},
    "receber": {"receber", "obter"},
    "selecionar": {"selecionar", "escolher"},
    "configurar": {"configurar", "ajustar", "personalizar"},
    "monitorar": {"monitorar", "acompanhar", "rastrear"},
    "registrar": {"registrar", "anotar"},
    "criar": {"criar", "gerar"},
    "ler": {"ler", "ouvir"},
}
VERBO_CANON = {v: canon for canon, vs in SINONIMOS_VERBO.items() for v in vs}

MODIFICADORES = {
    "pequeno", "pequena", "menor", "gerenciavel", "claro", "clara", "simples", "curto", "curta",
    "adaptado", "adaptada", "personalizado", "personalizada", "opcional", "guiado", "guiada",
    "rapido", "rapida", "suave", "basico", "basica", "facil", "automatico", "automatica",
    "inteligente", "tdah", "tea", "autismo", "neurodivergente", "neurodivergencia",
}


def norm(texto: str) -> str:
    t = unicodedata.normalize("NFKD", texto.casefold())
    t = "".join(c for c in t if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9 ]+", " ", t)


def stem(w: str) -> str:
    if len(w) <= 3:
        return w
    for suf, rep in (("coes", "cao"), ("oes", "ao"), ("ais", "al"), ("eis", "el"),
                     ("res", "r"), ("zes", "z"), ("ns", "m")):
        if w.endswith(suf) and len(w) > len(suf) + 1:
            return w[: -len(suf)] + rep
    if w.endswith("s") and not w.endswith("ss"):
        return w[:-1]
    return w


def tokens(nome: str) -> frozenset[str]:
    toks = [stem(w) for w in norm(nome).split() if w not in STOP and len(w) > 1]
    if toks:
        toks[0] = VERBO_CANON.get(toks[0], toks[0])
    return frozenset(t for t in toks if t not in MODIFICADORES)


def jaccard(a: frozenset[str], b: frozenset[str]) -> float:
    if not a or not b:
        return 0.0
    inter = len(a & b)
    return inter / (len(a) + len(b) - inter)


def carregar_features(model_path: Path) -> tuple[list[dict], dict]:
    model = json.loads(model_path.read_text(encoding="utf-8"))
    feats = []
    for cat in model["feature_model"]:
        for f in cat["features"]:
            feats.append({
                "id": f["id"],
                "name": f["name"],
                "category": cat["name"],
                "apps": int(f.get("technically_complete_apps") or 0),
                "observed": int(f.get("observed_apps_including_incomplete") or 0),
            })
    return feats, model.get("statistics", {})


def agrupar(feats: list[dict], limiar: float) -> list[list[int]]:
    toks = [tokens(f["name"]) for f in feats]
    ordem = sorted(range(len(feats)),
                   key=lambda i: (-feats[i]["observed"], -feats[i]["apps"], len(feats[i]["name"]), feats[i]["name"]))
    lideres: list[int] = []
    clusters: dict[int, list[int]] = {}
    for i in ordem:
        alvo = None
        ti = toks[i]
        for lid in lideres:
            tl = toks[lid]
            menor, maior = sorted((len(ti), len(tl)))
            if maior and menor / maior < limiar:  # Jaccard <= menor/maior: nem precisa calcular
                continue
            if jaccard(ti, tl) >= limiar:
                alvo = lid
                break
        if alvo is None:
            lideres.append(i)
            clusters[i] = [i]
        else:
            clusters[alvo].append(i)
    return [clusters[l] for l in lideres]


def apps_por_feature(matrix_path: Path) -> dict[str, set[str]]:
    por: dict[str, set[str]] = defaultdict(set)
    with matrix_path.open(encoding="utf-8-sig", newline="") as fh:
        for row in csv.DictReader(fh):
            por[norm(row["feature"]).strip()].add(row["appId"])
    return por


def escrever_csv(path: Path, campos: list[str], linhas: list[dict], force: bool) -> None:
    if path.exists() and not force:
        raise SystemExit(f"Arquivo já existe; use --force para sobrescrever: {path}")
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=campos)
        w.writeheader()
        w.writerows(linhas)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", required=True, type=Path, help="foda-model.json")
    ap.add_argument("--matrix", type=Path, help="app-feature-matrix.csv (opcional; dá apps exatos por cluster)")
    ap.add_argument("--threshold", type=float, default=0.7, help="limiar de Jaccard (padrão 0.7)")
    ap.add_argument("--out-dir", type=Path, help="pasta de saída (padrão: a do modelo)")
    ap.add_argument("--force", action="store_true", help="sobrescrever saídas existentes")
    args = ap.parse_args()

    feats, stats = carregar_features(args.model)
    out_dir = args.out_dir or args.model.parent
    out_dir.mkdir(parents=True, exist_ok=True)
    grupos = agrupar(feats, args.threshold)

    apps_nome = apps_por_feature(args.matrix) if args.matrix else None
    den_com_features = stats.get("apps_with_features") or 0

    linhas, mapa = [], []
    for k, membros in enumerate(grupos, start=1):
        cid = f"k{k:04d}"
        lider = feats[membros[0]]
        cats = Counter()
        for i in membros:
            cats[feats[i]["category"]] += max(feats[i]["observed"], 1)
        if apps_nome is not None:
            apps = set()
            for i in membros:
                apps |= apps_nome.get(norm(feats[i]["name"]).strip(), set())
            n_apps, exato = len(apps), True
        else:
            n_apps, exato = sum(feats[i]["observed"] for i in membros), False
        linhas.append({
            "cluster_id": cid,
            "nome_canonico": lider["name"],
            "categoria": cats.most_common(1)[0][0],
            "categorias_distintas": len(cats),
            "n_membros": len(membros),
            "apps": n_apps,
            "apps_exato": exato,
            "prevalencia_entre_apps_com_features": round(n_apps / den_com_features, 6) if den_com_features else "",
            "revisar": bool(len(membros) > 25 or len(cats) > 3),
            "membros": " | ".join(feats[i]["name"] for i in membros),
        })
        for i in membros:
            mapa.append({"feature_id": feats[i]["id"], "feature": feats[i]["name"],
                         "cluster_id": cid, "nome_canonico": lider["name"]})

    escrever_csv(out_dir / "feature-clusters.csv",
                 ["cluster_id", "nome_canonico", "categoria", "categorias_distintas", "n_membros", "apps",
                  "apps_exato", "prevalencia_entre_apps_com_features", "revisar", "membros"],
                 sorted(linhas, key=lambda r: (-r["apps"], -r["n_membros"], r["nome_canonico"])), args.force)
    escrever_csv(out_dir / "feature-cluster-map.csv", ["feature_id", "feature", "cluster_id", "nome_canonico"],
                 mapa, args.force)

    tamanhos = Counter(r["n_membros"] for r in linhas)
    resumo = {
        "limiar": args.threshold,
        "features_antes": len(feats),
        "clusters_depois": len(grupos),
        "reducao_percentual": round(100 * (1 - len(grupos) / len(feats)), 1),
        "clusters_com_mais_de_um_membro": sum(1 for r in linhas if r["n_membros"] > 1),
        "maior_cluster": max(r["n_membros"] for r in linhas),
        "clusters_marcados_para_revisao": sum(1 for r in linhas if r["revisar"]),
        "features_em_cluster_unitario": tamanhos.get(1, 0),
        "apps_exatos": apps_nome is not None,
        "aviso": "Clusters são propostas lexicais para revisão; não validam significado.",
    }
    (out_dir / "feature-clusters-resumo.json").write_text(
        json.dumps(resumo, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps(resumo, indent=2, ensure_ascii=False))
    print("\nMaiores clusters:")
    for r in sorted(linhas, key=lambda r: -r["n_membros"])[:8]:
        print(f"  [{r['n_membros']:>3}] {r['nome_canonico']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())