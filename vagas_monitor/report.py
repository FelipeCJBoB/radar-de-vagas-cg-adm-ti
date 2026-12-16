"""Relatórios: Markdown (reports/), JSON (dados da rodada) e HTML (painel em docs/)."""
from __future__ import annotations

import json
import shutil
from datetime import date, datetime
from pathlib import Path

from jinja2 import Environment, BaseLoader

from . import skills
from .config import ROOT, env
from .models import Job

LEVEL_PT = {"junior": "Júnior", "pleno": "Pleno", "senior": "Sênior", "unknown": "—"}
WP_PT = {"remote": "Remoto", "hybrid": "Híbrido", "onsite": "Presencial", "unknown": ""}
SOURCE_PT = {"linkedin": "LinkedIn", "indeed": "Indeed", "gupy": "Gupy", "claude": "Avaliação por IA", "ia": "Avaliação por IA",
             "telegram": "Telegram", "email": "E-mail"}


def _age(date_posted: str | None, today: date) -> int | None:
    if not date_posted:
        return None
    try:
        return (today - date.fromisoformat(date_posted[:10])).days
    except ValueError:
        return None


REMOTO_TXT = {"nao": "sem vagas remotas", "aceitar": "Remoto (Brasil) incluído",
              "preferir": "Remoto (Brasil) incluído", "somente": "Somente remoto (Brasil)"}


def resumo_cidades(cidades: list[str], limite: int = 8) -> str:
    """Lista curta para o cabeçalho: com alcance de estado inteiro são centenas de nomes."""
    if len(cidades) <= limite:
        return ", ".join(cidades)
    return ", ".join(cidades[:limite]) + f" e mais {len(cidades) - limite}"


def build_context(jobs: list[Job], cfg: dict, run_dt: datetime, lookback_days: int,
                  source_counts: dict, errors: dict, state_stats: dict,
                  taxonomia: dict | None = None) -> dict:
    today = run_dt.date()
    jl = []
    for j in jobs:
        d = j.to_dict()
        d["age_days"] = _age(j.date_posted, today)
        jl.append(d)
    cats = {k: {"nome": v["nome"], "prioridade": v.get("prioridade", 9)} for k, v in cfg["categorias"].items()}
    by_cat = {k: sum(1 for j in jl if j["category"] == k) for k in cats}
    by_city = {c: sum(1 for j in jl if j["matched_city"] == c) for c in cfg["cidades"]}
    by_city["Remoto"] = sum(1 for j in jl if not j["matched_city"] and j["workplace"] == "remote")
    return {
        "run_date": today.isoformat(),
        "run_date_br": today.strftime("%d/%m/%Y"),
        "run_time": run_dt.strftime("%H:%M"),
        "lookback_days": lookback_days,
        "jobs": jl,
        "total": len(jl),
        "new_count": sum(1 for j in jl if j["is_new"]),
        "categorias": cats,
        "cidades": list(cfg["cidades"]),
        "cidades_resumo": resumo_cidades(list(cfg["cidades"])),
        "remoto": cfg.get("_remoto", "aceitar"),
        "areas": [c["nome"] for c in sorted(cfg["categorias"].values(), key=lambda c: c.get("prioridade", 99))],
        "by_category": by_cat,
        "by_city": by_city,
        "source_counts": source_counts,
        "errors": errors,
        # quantas vagas realmente receberam nota da IA: a legenda da estrela só
        # aparece quando há estrela, e diz de quantas vagas ela fala
        "ai_count": sum(1 for j in jl if j.get("fit") is not None),
        # mapa "o mercado presencial x o remoto cobram o quê"
        "mercado": skills.analyze(jl, taxonomia or {}),
        "top_n": int(cfg.get("relatorio", {}).get("top_n", 20)),
        "report_url": cfg.get("relatorio", {}).get("url_publica") or env("REPORT_URL") or "",
        "state_stats": state_stats,
        # o JSON guarda a descrição inteira: `render` pode reextrair dela sozinha
        "descricao_completa": True,
    }


# ----------------------------------------------------------------------------
# Markdown
# ----------------------------------------------------------------------------
def _company(j: dict) -> str:
    """Nome da empresa para exibição, explicitando quando a fonte não informou.

    O Indeed às vezes publica sem o campo. Quando o link de candidatura aponta para
    o ATS da empresa, o nome é inferido do subdomínio e marcado como tal; quando nem
    isso existe, o card diz que não há empresa em vez de mostrar um traço mudo.
    """
    nome = (j.get("company") or "").strip()
    if not nome:
        return "Empresa não informada"
    return nome + (" (inferida)" if "empresa-inferida" in (j.get("tags") or []) else "")


def _md_place(j: dict) -> str:
    if j["matched_city"]:
        wp = WP_PT.get(j["workplace"], "")
        return j["matched_city"] + (f" ({wp.lower()})" if wp else "")
    if j["workplace"] == "remote":
        return "Remoto"
    return j["location"] or "—"


def _md_date(j: dict) -> str:
    if not j["date_posted"]:
        return "—"
    try:
        d = date.fromisoformat(j["date_posted"][:10]).strftime("%d/%m")
    except ValueError:
        return j["date_posted"]
    a = j["age_days"]
    return d if a is None else (f"{d} (hoje)" if a == 0 else f"{d} ({a}d)")


def _md_row(j: dict, cats: dict, with_cat: bool = True) -> str:
    title = j["title"].replace("|", "/").strip()
    fit = f" ★{j['fit']}/10" if j.get("fit") is not None else ""
    cells = [
        f"**{j['score']}**{fit}",
        f"[{title}]({j['url']})" + (" 🆕" if j["is_new"] else ""),
        _company(j).replace("|", "/"),
        _md_place(j),
        LEVEL_PT.get(j["seniority"], "—"),
    ]
    if with_cat:
        cells.append(cats.get(j["category"], {}).get("nome", "—"))
    cells += [SOURCE_PT.get(j["source"], j["source"]), _md_date(j)]
    row = "| " + " | ".join(cells) + " |"
    if j.get("fit_note"):
        row += f"\n| | ↳ _{j['fit_note'].replace('|', '/')}_ | | | | | | |" if with_cat else \
               f"\n| | ↳ _{j['fit_note'].replace('|', '/')}_ | | | | | |"
    return row


def _secao_mercado(ctx: dict, limite: int = 30) -> list[str]:
    """Ranking das tecnologias: em quantas vagas cada uma aparece."""
    m = ctx.get("mercado") or {}
    ranking = m.get("ranking") or []
    if not ranking:
        return []
    am = m["amostra"]
    cab = ["| # | Tecnologia | Vagas | % | Região | Remoto |", "|---:|---|---:|---:|---:|---:|"]
    def linha(i, r):
        return f"| {i} | **{r['nome']}** | {r['n']} | {r['pct']:.0f}% | {r['n_regional']} | {r['n_remoto']} |"
    out = ["## Tecnologias mais pedidas", "",
           f"Em quantas vagas cada tecnologia aparece, contando uma vez por vaga, sobre as "
           f"**{am['com_descricao']}** vagas com descrição (de {am['total']} no escopo): "
           f"{am['regional']} na região e {am['remoto']} remotas.", ""]
    out += cab + [linha(i, r) for i, r in enumerate(ranking[:limite], 1)] + [""]
    resto = ranking[limite:]
    if resto:
        out += [f"<details><summary>Mais {len(resto)} tecnologias citadas</summary>", ""]
        out += cab + [linha(i, r) for i, r in enumerate(resto, limite + 1)]
        out += ["", "</details>", ""]
    return out


def render_markdown(ctx: dict) -> str:
    cats = ctx["categorias"]
    jobs = ctx["jobs"]
    new_jobs = [j for j in jobs if j["is_new"]]
    src = " · ".join(f"{SOURCE_PT.get(k, k)} {v}" for k, v in ctx["source_counts"].items())
    out = [
        f"# Radar de Vagas — {ctx['run_date_br']}",
        "",
        f"**{ctx['new_count']} vagas novas** · {ctx['total']} na janela de {ctx['lookback_days']} dias · "
        f"gerado {ctx['run_date_br']} {ctx['run_time']}  ",
        f"Fontes (brutas): {src or '—'}  ",
        "Cidades: " + ctx["cidades_resumo"] + " · " + REMOTO_TXT.get(ctx["remoto"], "") + "  ",
        "Por categoria: " + " · ".join(f"{cats[k]['nome']} {v}" for k, v in ctx["by_category"].items()) + "  ",
        "Por local: " + " · ".join(f"{k} {v}" for k, v in ctx["by_city"].items() if v),
        "",
    ]
    if ctx["errors"]:
        out += ["> ⚠️ Problemas nesta rodada: " +
                "; ".join(f"**{SOURCE_PT.get(k, k)}** — {v}" for k, v in ctx["errors"].items()), ""]

    hdr = "| Score | Vaga | Empresa | Local | Nível | Categoria | Fonte | Publicada |\n|---:|---|---|---|---|---|---|---|"
    out += [f"## Destaques — top {min(ctx['top_n'], len(new_jobs))} novas", ""]
    if new_jobs:
        out += [hdr] + [_md_row(j, cats) for j in new_jobs[: ctx["top_n"]]] + [""]
    else:
        out += ["_Nenhuma vaga nova nesta rodada._", ""]

    out += _secao_mercado(ctx)

    hdr2 = "| Score | Vaga | Empresa | Local | Nível | Fonte | Publicada |\n|---:|---|---|---|---|---|---|"
    for key in sorted(cats, key=lambda k: cats[k]["prioridade"]):
        group = [j for j in jobs if j["category"] == key]
        if not group:
            continue
        out += [f"## {cats[key]['nome']} ({len(group)})", ""]
        local = [j for j in group if j["matched_city"]]
        remote = [j for j in group if not j["matched_city"]]
        if local:
            out += [f"### Na região ({len(local)})", "", hdr2] + [_md_row(j, cats, False) for j in local] + [""]
        if remote:
            out += [f"### Remoto ({len(remote)})", "", hdr2] + [_md_row(j, cats, False) for j in remote] + [""]

    legenda = ("Score = regras explícitas (categoria no título +30, nível-alvo +25, cidade-alvo +20, "
               "remoto preferido +12, skills do currículo até +18, nível distante −30).")
    if ctx["ai_count"]:
        legenda += (f" ★ = avaliação do Claude (0–10), aplicada às {ctx['ai_count']} melhores vagas novas "
                    f"de um total de {ctx['new_count']}.")
    legenda += " 🆕 = não apareceu em rodadas anteriores."
    out += ["---", "", legenda, ""]
    return "\n".join(out)


# ----------------------------------------------------------------------------
# HTML (painel) — mesmo arquivo serve como Artifact e como página do GitHub Pages
# ----------------------------------------------------------------------------
HTML_TEMPLATE = (Path(__file__).parent / "painel.html").read_text(encoding="utf-8")


def render_html(ctx: dict) -> str:
    env_ = Environment(loader=BaseLoader(), autoescape=True)
    tpl = env_.from_string(HTML_TEMPLATE)
    data = {k: ctx[k] for k in ("jobs", "total", "new_count", "categorias", "cidades", "run_date_br")}
    # o painel só mostra os primeiros 600 caracteres; a descrição completa fica no
    # JSON da rodada, que é de onde `render` reextrai as tecnologias
    data["jobs"] = [{**j, "description": (j.get("description") or "")[:1200]} for j in ctx["jobs"]]
    data["mercado"] = ctx.get("mercado") or {}
    data_json = json.dumps(data, ensure_ascii=False).replace("<", "\\u003c").replace("\u2028", "\\u2028")
    return tpl.render(**ctx, source_pt=SOURCE_PT, data_json=data_json,
                      remoto_txt=REMOTO_TXT.get(ctx.get("remoto"), ""))


# ----------------------------------------------------------------------------
def write_all(ctx: dict, cfg: dict) -> dict:
    rel = cfg.get("relatorio", {})
    folder = ROOT / rel.get("pasta", "reports")
    folder.mkdir(parents=True, exist_ok=True)
    md_path = folder / f"{ctx['run_date']}.md"
    # LF sempre: no Windows o padrão seria CRLF, e cada rodada local viraria um
    # diff do arquivo inteiro contra o que o robô do GitHub (Linux) gera
    lf = "\n"
    md_path.write_text(render_markdown(ctx), encoding="utf-8", newline=lf)
    shutil.copyfile(md_path, folder / "LATEST.md")
    json_path = folder / f"{ctx['run_date']}.json"
    json_path.write_text(json.dumps(ctx, ensure_ascii=False, indent=1), encoding="utf-8", newline=lf)
    html_path = ROOT / rel.get("html", "docs/index.html")
    html_path.parent.mkdir(parents=True, exist_ok=True)
    html_path.write_text(render_html(ctx), encoding="utf-8", newline=lf)
    return {"md": md_path, "latest": folder / "LATEST.md", "json": json_path, "html": html_path}


def load_context(json_path: Path) -> dict:
    """Lê o JSON de uma rodada, completando campos que versões anteriores não gravavam.

    O comando `render` existe para refazer o Markdown e o painel de rodadas passadas.
    Sem esse preenchimento, um relatório antigo derruba o render assim que a versão
    nova passa a ler uma chave que não existia quando ele foi gerado.
    """
    ctx = json.loads(Path(json_path).read_text(encoding="utf-8"))
    jobs = ctx.get("jobs") or []
    ctx.setdefault("jobs", jobs)
    ctx.setdefault("ai_count", sum(1 for j in jobs if j.get("fit") is not None))
    ctx.setdefault("total", len(jobs))
    ctx.setdefault("new_count", sum(1 for j in jobs if j.get("is_new")))
    ctx.setdefault("errors", {})
    # JSON de rodadas anteriores não tem estas chaves
    ctx.setdefault("cidades_resumo", resumo_cidades(list(ctx.get("cidades") or [])))
    ctx.setdefault("remoto", "aceitar")
    ctx.setdefault("areas", [c["nome"] for c in sorted((ctx.get("categorias") or {}).values(),
                                                         key=lambda c: c.get("prioridade", 99))])
    # O ranking é recalculado, e não lido do arquivo, para refletir a taxonomia
    # atual sem coletar tudo de novo: as tecnologias de cada vaga são reextraídas da
    # descrição gravada, que é a completa desde `descricao_completa`.
    # JSON anterior a isso guarda só 1200 caracteres; nele, soma-se o que a coleta
    # gravou e ainda existe na taxonomia, para não perder o que vinha depois do corte.
    # É aproximado (algumas chaves antigas tinham sentido mais largo) e só vale
    # para rodadas antigas.
    tax = skills.load_taxonomy(ROOT)
    if tax and any(j.get("description") or j.get("skills") for j in jobs):
        legado = not ctx.get("descricao_completa")
        validas = set((tax.get("habilidades") or {}))
        for j in jobs:
            novas = (skills.extract(f"{j.get('title', '')}\n{j['description']}", tax)
                     if j.get("description") else [])
            antigas = [k for k in (j.get("skills") or []) if k in validas] if legado else []
            j["skills"] = list(dict.fromkeys(novas + antigas))
        ctx["mercado"] = skills.analyze(jobs, tax)
    ctx.setdefault("mercado", {})
    ctx.setdefault("source_counts", {})
    ctx.setdefault("report_url", "")
    ctx.setdefault("top_n", 20)
    ctx.setdefault("state_stats", {})
    return ctx
