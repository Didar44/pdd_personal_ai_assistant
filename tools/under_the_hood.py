"""Under the hood: a page that shows step by step how the agent answers a question (for the demo and defense).

    python tools/under_the_hood.py            # opens http://127.0.0.1:8013/
    python tools/under_the_hood.py --local    # ignore cloud keys, start with the local Ollama model
    python tools/under_the_hood.py --once "Можно ли обгонять на мосту?" --out trace.html

The page switches the mode (model from .env, local model, no model), the student profile and the self-check.
The app is not changed: the trace is collected by wrappers around the corpus, the model and the LangGraph nodes.
Shown: typo fixes and thesaurus, top-5 of every retriever (BM25, character n-grams, embeddings), RRF fusion,
the path through the graph, model and tool calls, the self-check and the citation check.
"""
import argparse
import html
import json
import os
import sys
import time
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Lock, Thread
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

TRACE = None  # the trace of the question being answered; the server answers one request at a time


class Trace:
    def __init__(self):
        self.steps, self.started = [], time.perf_counter()

    def add(self, kind, **data):
        self.steps.append({'kind': kind, 'at': time.perf_counter() - self.started, **data})


def note(kind, **data):
    if TRACE is not None:
        TRACE.add(kind, **data)


# --- Instrumentation -------------------------------------------------------------------------------------------
def instrument_corpus(corpus, pdd, cite):
    def top(target, scores, limit=5):
        order = target.rank_chunks(scores)
        return [(rule_id, float(scores[index]), cite(target.by_id[rule_id])) for rule_id, index in
                target.to_rules(order, limit)]

    def wrap(target, name, label):
        original = getattr(target, name)

        def scored(query):
            started = time.perf_counter()
            scores = original(query)
            note('ranking', method=label, top=top(target, scores), ms=1000 * (time.perf_counter() - started))
            return scores

        setattr(target, name, scored)

    for target in filter(None, (corpus, corpus.main)):
        wrap(target, 'bm25_scores', 'BM25 (lemmas)')
        wrap(target, 'char_scores', 'Character n-grams (TF-IDF)')
    wrap(corpus, 'dense_scores', 'Embeddings bge-m3')
    kazakh = getattr(corpus, 'kazakh', None)
    if kazakh is not None:
        for target in filter(None, (kazakh, kazakh.main)):  # kazakh.main: the Kazakh Rules without the appendices
            wrap(target, 'bm25_scores', 'BM25 (5-letter prefixes)')
            wrap(target, 'char_scores', 'Character n-grams (TF-IDF)')
        wrap(kazakh, 'dense_scores', 'Embeddings bge-m3')
    active = [corpus]  # the index the current question is searched in: Russian or Kazakh

    original_rrf = pdd.rrf

    def fused(rankings, k=60, weights=None):
        order = original_rrf(rankings, k, weights)
        note('fusion', weights=list(weights or []),
             top=[(rule_id, cite(active[0].by_id[rule_id])) for rule_id, _ in active[0].to_rules(order, 5)])
        return order

    pdd.rrf = fused
    search = corpus.search_passages

    def traced_search(question, limit=5, dense_query=None):
        restored = pdd.kazakh_query(question) if kazakh is not None else None
        in_kazakh = restored is not None
        active[0] = kazakh if in_kazakh else corpus
        expanded = pdd.expand(question) if corpus.expansion and not in_kazakh else question
        # Kazakh typed without its letters or in Latin is searched with them restored («кимге» → «кімге»).
        note('search', question=question, added=expanded[len(question):].strip(), dense_query=dense_query,
             restored=restored if in_kazakh and restored != question else '',
             signs=bool(pdd.SIGN_INTENT.search(question)), kazakh=in_kazakh)
        corpus.last_error = None
        started = time.perf_counter()
        found = search(question, limit, dense_query)
        note('search_result', ms=1000 * (time.perf_counter() - started),
             dense_error=repr(corpus.last_error) if corpus.last_error else None,
             top=[(rule['id'], cite(rule), rule.get('passage', rule['text'])) for rule in found])
        return found

    corpus.search_passages = traced_search


def instrument_model(client, citation):
    original = client.agent_message

    def traced(messages, tools, max_tokens=None):
        started = time.perf_counter()
        try:
            reply = original(messages, tools, max_tokens)
        except Exception as error:
            cause = error.__cause__ or error
            note('llm_error', seconds=time.perf_counter() - started, error=f'{type(cause).__name__}: {cause}'[:600])
            raise
        calls = reply.get('tool_calls') or []
        text = reply.get('content') or ''
        note('llm', messages=len(messages), tools=len(tools), seconds=time.perf_counter() - started,
             calls=[(c['function']['name'], c['function']['arguments']) for c in calls] if calls else [],
             text='' if calls else text, cited=list(dict.fromkeys(citation.findall(text))) if not calls else [])
        return reply

    client.agent_message = traced


def traced_agent_class(StudyAgent):
    class TracedAgent(StudyAgent):
        def route(self, state):
            decision = super().route(state)
            note('query', query=state.get('query'))
            note('node', node='START', decision=decision)
            return decision

        def model_tools(self, state):
            note('node', node='model_tools')
            return super().model_tools(state)

        def after_model(self, state):
            decision = super().after_model(state)
            note('edge', decision=decision, notice=state.get('notice'))
            return decision

        def check_answer(self, state):
            note('node', node='self_check', problems=self.problems(state))
            return super().check_answer(state)

        def local_tools(self, state):
            note('node', node='local_tools')
            return super().local_tools(state)

        def execute(self, name, arguments, profile):
            result = super().execute(name, arguments, profile)
            summary = ([cite_label(rule) for rule in result.get('sources', [])] or
                       ([f"task «{result['practice']['topic']}»: {result['practice']['question']}"]
                        if result.get('practice') else []) or
                       [item['question'] for item in result.get('mistakes', [])] or
                       ([f"weak topics: {', '.join(result['weak_topics']) or 'none'}"] if 'weak_topics' in result else []))
            note('tool', name=name, arguments=arguments, summary=summary or ['empty'])
            return result

    return TracedAgent


def cite_label(rule):
    from agent import cite
    return cite(rule).replace('\u00a0', ' ')


# --- Page ------------------------------------------------------------------------------------------------------
STYLE = """
:root{--bg:#f6f7f9;--card:#fff;--ink:#1c2430;--muted:#667085;--line:#dfe3ea;--accent:#2563eb;--ok:#15803d;
--bad:#b42318;--warn:#b54708;--soft:#eef3ff}
*{box-sizing:border-box}body{margin:0;font:15px/1.5 system-ui,Segoe UI,sans-serif;background:var(--bg);color:var(--ink)}
main{max-width:1100px;margin:0 auto;padding:24px}h1{font-size:22px;margin:0 0 4px}h2{font-size:16px;margin:0 0 10px}
.sub{color:var(--muted);margin:0 0 16px}form{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:18px}
input[type=text]{flex:1;min-width:280px;padding:10px 12px;border:1px solid var(--line);border-radius:8px;font-size:15px}
button,select{padding:10px 14px;border-radius:8px;border:1px solid var(--line);background:#fff;font-size:14px}
button.primary{background:var(--accent);color:#fff;border-color:var(--accent)}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:16px;margin-bottom:14px}
.step{display:inline-block;background:var(--accent);color:#fff;border-radius:999px;width:24px;height:24px;
text-align:center;line-height:24px;font-size:13px;margin-right:8px}
.cols{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:10px}
.col{border:1px solid var(--line);border-radius:8px;padding:10px}.col h3{font-size:13px;margin:0 0 6px;color:var(--muted)}
ol{margin:0;padding-left:20px}li{margin:2px 0}.score{color:var(--muted);font-size:12px}
.hit{background:#dcfce7;border-radius:4px;padding:0 3px}.tag{display:inline-block;font-size:12px;border-radius:999px;
padding:1px 8px;margin-left:6px;background:var(--soft);color:var(--accent)}.bad{color:var(--bad)}.ok{color:var(--ok)}
.warn{color:var(--warn)}pre{white-space:pre-wrap;background:#f8fafc;border:1px solid var(--line);border-radius:8px;
padding:10px;margin:6px 0;font:13px/1.5 ui-monospace,Consolas,monospace}mark{background:#fde68a;border-radius:3px}
.answer{white-space:pre-wrap;font-size:15px}.meta{display:flex;gap:18px;flex-wrap:wrap;color:var(--muted);font-size:13px}
.timeline>div{border-left:3px solid var(--line);padding:4px 0 8px 12px;margin-left:6px}
.timeline .llm{border-color:var(--accent)}.timeline .tool{border-color:var(--ok)}.timeline .check{border-color:var(--warn)}
.history{color:var(--muted);font-size:13px;margin-bottom:10px}svg text{font:12px system-ui,sans-serif}
.passage{color:var(--muted);font-size:13px}
"""

GRAPH_EDGES = {  # (from, to): (svg path, label, label x, label y)
    ('START', 'model_tools'): ('M66 92 L150 92', 'LLM set', 108, 82),
    ('START', 'local_tools'): ('M50 108 Q50 158 420 158', 'no LLM', 200, 182),
    ('model_tools', 'END'): ('M330 92 L702 92', 'answer accepted', 610, 84),
    ('model_tools', 'self_check'): ('M250 68 Q262 26 420 22', 'problem in answer', 300, 14),
    ('self_check', 'model_tools'): ('M420 40 Q340 44 300 68', 'retry with feedback', 345, 62),
    ('model_tools', 'local_tools'): ('M290 116 Q310 150 420 152', 'model error', 345, 130),
    ('local_tools', 'END'): ('M590 158 Q712 158 718 110', '', 0, 0),
}
GRAPH_NODES = {'model_tools': (150, 68, 180, 48, 'Model + 5 tools'),
               'self_check': (420, 8, 170, 44, 'Self-check'),
               'local_tools': (420, 136, 170, 44, 'Fallback (no LLM)')}


def graph_svg(path):
    taken = set(zip(path, path[1:]))
    visited = set(path)
    parts = ['<svg viewBox="0 0 760 196" width="100%" role="img" aria-label="LangGraph graph">',
             '<defs><marker id="a" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" '
             'orient="auto"><path d="M0 0L10 5L0 10z" fill="#98a2b3"/></marker><marker id="b" viewBox="0 0 10 10" '
             'refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto"><path d="M0 0L10 5L0 10z" '
             'fill="#2563eb"/></marker></defs>']
    for edge, (d, label, x, y) in GRAPH_EDGES.items():
        on = edge in taken
        dash = '' if on else ' stroke-dasharray="4 4"'
        parts.append(f'<path d="{d}" fill="none" stroke="{"#2563eb" if on else "#c9ced8"}" stroke-width="{3 if on else 1.5}"'
                     f' marker-end="url(#{"b" if on else "a"})"{dash}/>')
        if label:
            parts.append(f'<text x="{x}" y="{y}" text-anchor="{"middle" if edge[0] == "START" and edge[1] == "model_tools" else "start"}" fill="{"#2563eb" if on else "#98a2b3"}">{label}</text>')
    for name, (x, y, w, h, label) in GRAPH_NODES.items():
        on = name in visited
        parts.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="10" fill="{"#eef3ff" if on else "#fff"}" '
                     f'stroke="{"#2563eb" if on else "#c9ced8"}" stroke-width="{2 if on else 1}"/>'
                     f'<text x="{x + w / 2}" y="{y + h / 2 + 4}" text-anchor="middle" '
                     f'font-weight="{600 if on else 400}">{label}</text>')
    for name, cx in (('START', 50), ('END', 718)):
        parts.append(f'<circle cx="{cx}" cy="92" r="16" fill="#1c2430"/><text x="{cx}" y="96" fill="#fff" '
                     f'text-anchor="middle" style="font-size:8px;font-weight:700">{name}</text>')
    parts.append('</svg>')
    return ''.join(parts)


def esc(value):
    return html.escape(str(value))


def ranked(items, highlight):
    rows = []
    for item in items:
        rule_id, label = item[0], item[-1] if len(item) == 2 else item[2]
        score = f' <span class="score">{item[1]:.3f}</span>' if len(item) == 3 else ''
        cls = ' class="hit"' if rule_id in highlight else ''
        rows.append(f'<li><span{cls}>{esc(label)}</span>{score}</li>')
    return f'<ol>{"".join(rows)}</ol>' if rows else '<p class="score">nothing found</p>'


def scope(search, rankings):
    if search.get('kazakh'):
        dense = any(r['method'].startswith('Embeddings') for r in rankings)
        return ('Kazakh text of the Rules: embeddings only (word columns shown for comparison)' if dense else
                'Kazakh text of the Rules: word search (no embeddings)')
    return 'whole corpus: a question about signs' if search['signs'] else 'Rules + vehicle admission; signs weighted 0.3'


def render_search(group, number):
    search, rankings = group['search'], group['rankings']
    result, fusion = group.get('result') or {}, group.get('fusion')
    final = [item[0] for item in result.get('top', [])[:1]]
    out = [f'<div class="card"><h2><span class="step">{number}</span>Retrieval over the Rules'
           f'<span class="tag">{scope(search, rankings)}</span></h2>',
           f'<p>Query: <b>{esc(search["question"])}</b></p>']
    if search.get('restored'):
        out.append(f'<p>Kazakh typed without its letters: searched as <mark>{esc(search["restored"])}</mark></p>')
    if search['added']:
        out.append(f'<p>Thesaurus added wording from the Rules: <mark>{esc(search["added"])}</mark></p>')
    if search.get('dense_query') and search['dense_query'] != search['question']:
        out.append(f'<p class="score">Embeddings get the original text: «{esc(search["dense_query"])}»</p>')
    if rankings:
        out.append('<div class="cols">' + ''.join(
            f'<div class="col"><h3>{esc(r["method"])} · {r["ms"]:.0f} ms</h3>{ranked(r["top"], final)}</div>'
            for r in rankings) + '</div>')
    if fusion:
        weights = ', '.join(f'{w:g}' for w in fusion['weights'])
        out.append(f'<div class="col" style="margin-top:10px"><h3>RRF fusion: score = Σ weight / (60 + rank), '
                   f'weights ({weights})</h3>{ranked(fusion["top"], final)}</div>')
    if result.get('dense_error'):
        out.append(f'<p class="warn">Embeddings did not answer ({esc(result["dense_error"])}) — lexical search only.</p>')
    if result:
        fused = [item[0] for item in (fusion or {}).get('top', [])]
        changed = fused and [item[0] for item in result['top']] != fused
        out.append(f'<h3 style="margin:12px 0 6px;font-size:14px">Search result · {result["ms"]:.0f} ms'
                   + (' <span class="tag">order adjusted: definition, rule number or appendix weight</span>'
                      if changed else '') + '</h3><ol>')
        for position, (rule_id, label, passage) in enumerate(result['top']):
            # The first passage goes to the model in full; the rest are shortened here only for the page.
            limit = 700 if position == 0 else 220
            out.append(f'<li><b>{esc(label)}</b> <span class="score">{esc(rule_id)}</span>'
                       f'<div class="passage">{esc(passage[:limit])}{"…" if len(passage) > limit else ""}</div></li>')
        out.append('</ol>')
    out.append('</div>')
    return ''.join(out)


def highlight_citations(text, citation):
    return citation.sub(lambda match: f'<mark>{match[0]}</mark>', esc(text))


def render(question, steps, result, history, args, citation, total):
    blocks, number, path, group = [], 1, ['START'], None
    llm_calls = sum(step['kind'] == 'llm' for step in steps)
    tool_calls = sum(step['kind'] == 'tool' for step in steps)
    from rag import normalize
    query = normalize(question)
    intro = [f'<div class="card"><h2><span class="step">{number}</span>Question</h2><p><b>{esc(question)}</b></p>']
    if query != question.lower().replace('ё', 'е'):
        intro.append(f'<p>Typo fix: <mark>{esc(query)}</mark></p>')
    context = next((step for step in steps if step['kind'] == 'query'), None)
    if context and context.get('query') and context['query'] != query:
        intro.append(f'<p>Follow-up without a topic — the previous question is added: <mark>{esc(context["query"])}</mark></p>')
    blocks.append(''.join(intro) + '</div>')
    timeline = []
    for step in steps:
        kind = step['kind']
        if kind == 'search':
            group = {'search': step, 'rankings': []}
        elif kind == 'ranking' and group:
            group['rankings'].append(step)
        elif kind == 'fusion' and group:
            group['fusion'] = step
        elif kind == 'search_result' and group:
            group['result'] = step
            number += 1
            blocks.append(render_search(group, number))
            timeline.append(f'<div class="tool">🔎 search: {esc(", ".join(i[1] for i in step["top"][:3]) or "empty")}</div>')
            group = None
        elif kind == 'node':
            if step['node'] == 'START':
                path.append('model_tools' if step['decision'] == 'model' else 'local_tools')
            elif step['node'] == 'self_check':
                path.append('self_check')
                path.append('model_tools')
                timeline.append('<div class="check">⚠️ <b>self-check</b>: ' + esc('; '.join(step['problems'])) +
                                ' → answer sent back to the model</div>')
            elif step['node'] == 'local_tools' and path[-1] != 'local_tools':
                path.append('local_tools')
                timeline.append('<div class="check">↪ fallback: the answer is built without the model</div>')
        elif kind == 'edge':
            if step['decision'] == 'done':
                timeline.append('<div class="check ok">✓ self-check passed</div>')
            elif step['decision'] == 'fallback' and step.get('notice'):
                timeline.append(f'<div class="check bad">✗ the model did not answer: {esc(step["notice"])}</div>')
        elif kind == 'llm':
            head = (f'🤖 <b>model call</b> · {step["messages"]} messages, {step["tools"]} tools available · '
                    f'{step["seconds"]:.1f} s')
            if step['calls']:
                body = ''.join(f'<pre>→ {esc(name)}({esc(arguments)})</pre>' for name, arguments in step['calls'])
            else:
                body = f'<pre>{highlight_citations(step["text"], citation)}</pre>'
            timeline.append(f'<div class="llm">{head}{body}</div>')
        elif kind == 'llm_error':
            timeline.append(f'<div class="llm bad">🤖 <b>model call</b> · error after {step["seconds"]:.1f} s'
                            f'<pre>{esc(step["error"])}</pre></div>')
        elif kind == 'tool':
            timeline.append(f'<div class="tool">🛠 <b>{esc(step["name"])}</b>({esc(json.dumps(step["arguments"], ensure_ascii=False))})'
                            f' → {esc("; ".join(step["summary"][:5]))}</div>')
    if result is None:
        # Still running: show what is going on now, so a slow local model does not look like a frozen page.
        if not steps or steps[-1]['kind'] == 'query':
            waiting = 'preparing the query…'
        elif steps[-1]['kind'] in ('search', 'ranking', 'fusion'):
            waiting = 'searching the Rules (embeddings may be loading)…'
        elif path[-1] == 'model_tools':
            waiting = 'the model is thinking…'
        else:
            waiting = 'running the next step…'
        timeline.append(f'<div class="llm">⏳ <b>{waiting}</b> · {total:.0f} s</div>')
    else:
        path.append('END')
    number += 1
    blocks.append(f'<div class="card"><h2><span class="step">{number}</span>LangGraph: the path of this question</h2>'
                  f'{graph_svg(path)}<div class="timeline">{"".join(timeline)}</div></div>')
    if result is None:
        return ''.join(blocks)
    last = next((step for step in reversed(steps) if step['kind'] == 'llm' and not step['calls']), None)
    if last and last['cited']:
        kept = {source['id'] for source in result.get('sources', [])}
        number += 1
        items = ''.join(f'<li class="{"ok" if key in kept else "bad"}">{"✓" if key in kept else "✗ removed"} '
                        f'[{esc(key)}]</li>' for key in last['cited'])
        blocks.append(f'<div class="card"><h2><span class="step">{number}</span>Citation check</h2>'
                      f'<p class="score">A citation stays only if that rule was among the retrieved ones; otherwise it is cut, '
                      f'so the student never gets a made-up rule.</p><ul>{items}</ul></div>')
    number += 1
    sources = ''.join(f'<li>{esc(cite_label(rule))} <span class="score">{esc(rule["id"])}</span></li>'
                      for rule in result.get('sources', []))
    practice = (f'<p><b>Practice task</b> («{esc(result["practice"]["topic"])}»): '
                f'{esc(result["practice"]["question"])}</p>' if result.get('practice') else '')
    notice = f'<p class="warn">{esc(result["notice"])}</p>' if result.get('notice') else ''
    blocks.append(f'<div class="card"><h2><span class="step">{number}</span>Answer the student sees'
                  f'<span class="tag">{"model" if result.get("mode") == "llm" else "fallback"}</span></h2>'
                  f'<div class="answer">{esc(result.get("text", ""))}</div>{practice}{notice}'
                  f'{"<h3 style=font-size:14px>Sources</h3><ul>" + sources + "</ul>" if sources else ""}'
                  f'<div class="meta"><span>total {total:.1f} s</span><span>model calls: {llm_calls}</span>'
                  f'<span>tool calls: {tool_calls}</span></div></div>')
    return ''.join(blocks)


# Local models in order of preference: (Ollama name, extra request options). On a 4 GB laptop GPU the 4B model
# without thinking answers in 8-15 s per call, the 7B one (used in the report) in 20-40 s: half of it runs on the CPU.
# Each is a Modelfile with «FROM qwen3.5:4b» (or «FROM qwen2.5:7b»), «PARAMETER num_ctx 8192» and
# «PARAMETER temperature 0»: `ollama create qwen4b-8k -f Modelfile`. Without either the local mode is hidden.
LOCAL_MODELS = (('qwen4b-8k', {'reasoning_effort': 'none'}), ('qwen7b-8k', {}))
MODES = {'cloud': 'Model from .env (Groq)', 'local': 'Local model (Ollama)', 'none': 'No model: retrieval only'}


def ollama_has(model):
    try:
        with urllib.request.urlopen('http://127.0.0.1:11434/api/tags', timeout=2) as response:
            names = {item['name'] for item in json.load(response).get('models', [])}
    except (OSError, ValueError):
        return False
    return model in names or f'{model}:latest' in names


def local_model():
    return next(((name, options) for name, options in LOCAL_MODELS if ollama_has(name)), (None, {}))
PROFILES = {'empty': 'Profile: new student', 'demo': 'Profile: weak topic «Светофоры» (traffic lights)'}


def page(body, lab, choice, history, running=False):
    turns = ''.join(f'<div>{"🧑" if m["role"] == "user" else "🤖"} {esc(m["content"][:140])}</div>' for m in history[-6:])

    def select(name, values, current):
        return f'<select name="{name}">' + ''.join(
            f'<option value="{key}"{" selected" if key == current else ""}>{esc(label)}</option>'
            for key, label in values.items()) + '</select>'

    check = ' checked' if choice['self_check'] else ''
    return (f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>Under the hood — PDD assistant</title>'
            f'<meta name="viewport" content="width=device-width,initial-scale=1"><style>{STYLE}</style></head><body><main>'
            f'<h1>Under the hood of the PDD assistant</h1><p class="sub">Every step below is a real call of the app code '
            f'for this question. {esc(lab.describe(choice["mode"]))}</p>'
            f'<form method="post" action="/ask"><input type="text" name="q" autofocus required '
            f'placeholder="Question, e.g. можно ли ездить на лысой резине?"><button class="primary">Trace</button>'
            f'<button formaction="/reset" formnovalidate>New conversation</button>'
            f'<div style="flex-basis:100%;display:flex;gap:8px;flex-wrap:wrap;align-items:center">'
            f'{select("mode", lab.modes, choice["mode"])}{select("profile", PROFILES, choice["profile"])}'
            f'<label><input type="checkbox" name="self_check" value="1"{check}> self-check (loop in the graph)</label>'
            f'<input type="hidden" name="sent" value="1"></div></form>'
            f'{"<div class=history>Conversation so far:" + turns + "</div>" if turns else ""}'
            f'<div id="live" data-running="{1 if running else 0}">{body}</div></main>{LIVE_SCRIPT}</body></html>')


# --- Wiring ----------------------------------------------------------------------------------------------------
LOCAL_ENV = {'LLM_PROVIDER': 'openai', 'LLM_BASE_URL': 'http://127.0.0.1:11434/v1', 'LLM_EMBED_MODEL': 'bge-m3',
             'LLM_CHAT_MODEL': '', 'GROQ_API_KEY': '', 'OPENROUTER_API_KEY': '', 'GOOGLE_API_KEY': '',
             'OPENAI_API_KEY': '', 'LLM_API_KEY': ''}


class NoModel:
    chat_model, setup_notice = None, None


class Lab:
    """One corpus for every mode; an agent per (mode, self-check) is built on first use."""

    def __init__(self, local_only=False):
        import pdd
        from agent import CITATION, StudyAgent, cite
        from app import make_corpus
        from model import ModelClient

        self.ModelClient, self.citation = ModelClient, CITATION
        self.Agent = traced_agent_class(StudyAgent)
        self.cloud = None if local_only else ModelClient()
        embed_client = self.cloud if self.cloud and self.cloud.embedding_model else self.local_client()
        self.corpus = make_corpus(embed_client)
        if self.corpus.embedder:
            self.corpus.embedder.timeout = 300  # a cold Ollama load takes longer than the app's 10 s
        self.embeddings = embed_client.embedding_model if self.corpus.embedder else None
        instrument_corpus(self.corpus, pdd, cite)
        if self.cloud and self.cloud.chat_model:
            instrument_model(self.cloud, CITATION)
        self._local, self.agents = None, {}
        self.local_name, self.local_options = local_model()
        self.modes = {key: f'{label}: {self.local_name}' if key == 'local' else label for key, label in MODES.items()
                      if key == 'none' or (key == 'cloud' and self.cloud and self.cloud.chat_model) or
                      (key == 'local' and self.local_name)}
        self.practice = pdd.load_jsonl('practice_questions.jsonl')
        by_topic = {}
        for item in self.practice:
            by_topic.setdefault(item['topic'], []).append(item['id'])
        weak = by_topic.get('Светофоры', next(iter(by_topic.values())))
        strong = next(topic for topic in by_topic if topic != 'Светофоры')
        self.profiles = {'empty': ({}, [], []),
                         'demo': ({'Светофоры': {'right': 1, 'total': 4}, strong: {'right': 3, 'total': 3}},
                                  weak[:2], weak[:2] + by_topic[strong])}

    def local_client(self):
        saved = {key: os.environ.get(key) for key in LOCAL_ENV}
        os.environ.update(LOCAL_ENV, LLM_CHAT_MODEL=getattr(self, 'local_name', None) or 'qwen7b-8k')
        try:
            return self.ModelClient()
        finally:
            for key, value in saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value

    def model(self, mode):
        if mode == 'cloud':
            return self.cloud if self.cloud and self.cloud.chat_model else NoModel()
        if mode == 'local':
            if self._local is None:
                from langchain_openai import ChatOpenAI
                client = self.local_client()
                # A 7B model on a laptop GPU needs more than the 12 s the app gives a local server.
                client.__dict__['chat_client'] = ChatOpenAI(model=client.chat_model, base_url=client.base_url,
                                                            api_key='local', timeout=300, max_retries=0,
                                                            use_responses_api=False, max_tokens=2048,
                                                            **self.local_options)
                instrument_model(client, self.citation)
                self._local = client
            return self._local
        return NoModel()

    def describe(self, mode):
        model = self.model(mode) if mode != 'local' or self._local else None
        name = (model.chat_model if model and model.chat_model else
                f'{self.local_name} via Ollama' if mode == 'local' else 'none — the answer is built from the retrieved rule')
        if mode == 'cloud' and not (self.cloud and self.cloud.chat_model):
            name = 'no model set in .env — fallback mode'
        return f'Model: {name}. Embeddings: {self.embeddings or "none (lexical search only)"}.'

    def agent(self, mode, self_check):
        key = (mode, self_check)
        if key not in self.agents:
            self.agents[key] = self.Agent(self.corpus, self.practice, self.model(mode), self_check=self_check)
        return self.agents[key]


def answer(lab, choice, question, history):
    global TRACE
    TRACE = Trace()
    try:
        result = lab.agent(choice['mode'], choice['self_check']).run(question, history, *lab.profiles[choice['profile']])
    finally:
        steps, total, TRACE = TRACE.steps, time.perf_counter() - TRACE.started, None
    return render(question, steps, result, history, None, lab.citation, total), result


class Job:
    """The question being answered in the background; the page polls /live and draws the steps done so far."""

    def __init__(self):
        self.lock, self.running, self.question, self.trace = Lock(), False, '', None

    def start(self, lab, choice, question, history, state):
        global TRACE
        with self.lock:
            if self.running:
                return
            self.running, self.question, self.trace = True, question, Trace()
            TRACE = self.trace
        settings, trace = dict(choice), self.trace

        def work():
            global TRACE
            try:
                agent = lab.agent(settings['mode'], settings['self_check'])
                result = agent.run(question, history, *lab.profiles[settings['profile']])
                state['body'] = render(question, list(trace.steps), result, history, None, lab.citation,
                                       time.perf_counter() - trace.started)
                state['history'] += [{'role': 'user', 'content': question},
                                     {'role': 'assistant', 'content': result.get('text', '')}]
            except Exception as error:  # noqa: BLE001 — show the failure on the page, keep the server alive
                state['body'] = f'<div class="card bad">Error: {esc(repr(error))}</div>'
            finally:
                with self.lock:
                    TRACE, self.running = None, False

        Thread(target=work, name='under-the-hood', daemon=True).start()

    def live(self, lab):
        with self.lock:
            if not self.running:
                return None
            steps, total = list(self.trace.steps), time.perf_counter() - self.trace.started
        return render(self.question, steps, None, [], None, lab.citation, total)


LIVE_SCRIPT = """<script>
const live = document.querySelector('#live');
async function poll() {
  const response = await fetch('/live', {cache: 'no-store'});
  const data = await response.json();
  if (!data.running) { location.replace('/'); return; }
  live.innerHTML = data.html;
  setTimeout(poll, 1000);
}
if (live.dataset.running === '1') poll();
document.querySelector('form').addEventListener('submit', event => {
  const button = event.submitter;
  if (button && button.classList.contains('primary')) { button.disabled = true; button.textContent = 'Thinking…'; }
});
</script>"""


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--local', action='store_true', help='Start with the local model and ignore cloud keys.')
    parser.add_argument('--no-llm', action='store_true', help='Start in the no-model mode.')
    parser.add_argument('--port', type=int, default=8013)
    parser.add_argument('--no-browser', action='store_true', help='Do not open the browser.')
    parser.add_argument('--once', help='Trace one question and save the page (--out) instead of serving.')
    parser.add_argument('--out', default='under_the_hood.html')
    parser.add_argument('--profile', choices=tuple(PROFILES), default='empty', help='Student profile for --once.')
    args = parser.parse_args()
    lab = Lab(local_only=args.local)
    wanted = 'none' if args.no_llm else 'local' if args.local else 'cloud'
    if wanted not in lab.modes:
        print(f'Mode «{MODES[wanted]}» is not available (no key in .env or none of {", ".join(n for n, _ in LOCAL_MODELS)} '
              'in Ollama).')
    choice = {'mode': wanted if wanted in lab.modes else next(iter(lab.modes)), 'profile': args.profile,
              'self_check': True}
    if args.once:
        body, _ = answer(lab, choice, args.once, [])
        Path(args.out).write_text(page(body, lab, choice, []), encoding='utf-8')
        print(f'Saved: {Path(args.out).resolve()}')
        return
    state, job = {'history': [], 'body': ''}, Job()

    class Handler(BaseHTTPRequestHandler):
        def send(self, content_type, body):
            body = body.encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', f'{content_type}; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            path = urlsplit(self.path).path
            if path == '/live':
                html_now = job.live(lab)
                self.send('application/json', json.dumps({'running': html_now is not None, 'html': html_now or ''}))
            elif path == '/':
                live = job.live(lab)
                self.send('text/html', page(live if live is not None else state['body'], lab, choice,
                                            state['history'], running=live is not None))
            else:
                self.send_error(404)

        def do_POST(self):
            path = urlsplit(self.path).path
            length = min(int(self.headers.get('Content-Length') or 0), 10_000)
            form = parse_qs(self.rfile.read(length).decode('utf-8'))
            if form.get('sent') and not job.running:
                mode, profile = (form.get('mode') or [''])[0], (form.get('profile') or [''])[0]
                choice.update(mode=mode if mode in lab.modes else choice['mode'],
                              profile=profile if profile in PROFILES else choice['profile'],
                              self_check=bool(form.get('self_check')))
            if path == '/reset' and not job.running:
                state.update(history=[], body='')
            elif path == '/ask':
                question = (form.get('q') or [''])[0].strip()[:500]
                if question:
                    job.start(lab, choice, question, state['history'][-8:], state)
            self.send_response(303)
            self.send_header('Location', '/')
            self.end_headers()

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(('127.0.0.1', args.port), Handler)
    url = f'http://127.0.0.1:{args.port}/'
    print(f'Under the hood: {url}. Stop with Ctrl+C.')
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == '__main__':
    main()
