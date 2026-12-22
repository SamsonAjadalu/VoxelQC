import {bindViewResize, viewResizeHandle} from "./case-viewport.js";

export function supportingFigureViewer(host, fetchAsset, filename) {
  const choices = new Map();
  let current;

  function clear(session) {
    session.loading?.abort();
    session.evidence = undefined;
    session.body.replaceChildren();
    session.resize.hidden = true;
  }

  function message(session, text, retry, action = () => void load(session)) {
    const notice = document.createElement("p");
    notice.className = "feedback";
    notice.setAttribute("role", "status");
    notice.textContent = text;
    session.body.replaceChildren(notice);
    if (retry) {
      const button = document.createElement("button");
      button.textContent = retry;
      button.onclick = action;
      session.body.append(button);
    }
  }

  async function load(session, saved, onRetry) {
    clear(session);
    if (!session.details.open) return !saved;
    const id = session.choice.selected;
    const figure = session.figures.find(entry => entry.id === id);
    const asset = session.item.figures?.[id];
    if (!figure || (saved && saved.id !== id) || !asset) {
      message(session, saved ? "The saved supporting figure is unavailable." :
        `${figure?.name ?? "Figure"} is unavailable for this case.`);
      return false;
    }
    const loading = new AbortController();
    session.loading = loading;
    const {signal} = loading;
    message(session, "Loading figure…");
    try {
      const response = await fetchAsset(asset, signal, session.item, id);
      const revision = response.headers.get("ETag")?.match(/^"([a-f0-9]{64})"$/)?.[1];
      if (saved && revision !== saved.revision) {
        await response.body?.cancel();
        signal.throwIfAborted();
        message(session, "The saved supporting figure has changed.", "Show current figure");
        return false;
      }
      const blob = await response.blob();
      signal.throwIfAborted();
      const url = URL.createObjectURL(blob);
      signal.addEventListener("abort", () => URL.revokeObjectURL(url), {once:true});
      const image = new Image();
      image.alt = figure.name;
      image.src = url;
      image.draggable = false;
      await image.decode();
      signal.throwIfAborted();
      const caption = document.createElement("small");
      caption.className = "muted";
      caption.textContent = filename(asset);
      session.body.replaceChildren(image, caption);
      session.resize.hidden = false;
      if (revision) session.evidence = {id, revision};
      return !saved || Boolean(revision);
    } catch (error) {
      if (!signal.aborted) message(session, `Could not display ${figure.name}. ${error.message}`, "Retry figure",
        () => void load(session, saved, onRetry).then(onRetry));
      return false;
    }
  }

  function show(task, item) {
    if (current?.task === task && current.item === item) return;
    if (current) {
      current.choice.open = current.details.open;
      clear(current);
      current.controller.abort();
      current = undefined;
    }
    host.replaceChildren();
    const figures = task.supporting_figures ?? [];
    host.hidden = !item || !figures.length;
    if (host.hidden) return;
    if (!choices.has(task.name)) choices.set(task.name, {open:false, selected:figures[0].id});
    const choice = choices.get(task.name);
    const controller = new AbortController();
    const details = document.createElement("details");
    details.className = "panel";
    const summary = document.createElement("summary");
    summary.textContent = "Supporting figures";
    details.append(summary);
    const select = document.createElement("select");
    select.setAttribute("aria-label", "Supporting figure");
    const names = figures.map(figure => new Option(figure.name, figure.id));
    select.replaceChildren(...names);
    if (!figures.some(figure => figure.id === choice.selected)) choice.selected = figures[0].id;
    select.value = choice.selected;
    if (figures.length > 1) details.append(select);
    const body = document.createElement("div");
    body.id = "supporting-figure-image";
    body.className = "supporting-figure-image";
    body.tabIndex = 0;
    body.setAttribute("role", "region");
    body.setAttribute("aria-label", "Supporting figure image");
    if (choice.height) body.style.setProperty("--supporting-figure-height", `${choice.height}px`);
    const resize = viewResizeHandle("Resize supporting figure", "y", body.id);
    resize.hidden = true;
    bindViewResize(resize, {axis:"y", observe:body, signal:controller.signal,
      size:() => body.clientHeight, limits:() => [120, 900],
      apply:height => { choice.height = height; body.style.setProperty("--supporting-figure-height", `${height}px`); },
      reset:() => { delete choice.height; body.style.removeProperty("--supporting-figure-height"); }});
    details.append(body, resize);
    details.open = choice.open;
    host.append(details);
    const session = current = {task, item, figures, choice, controller, details, select, body, resize};
    details.ontoggle = () => {
      if (session !== current || choice.open === details.open) return;
      choice.open = details.open;
      if (choice.open) void load(session);
      else clear(session);
    };
    select.onchange = () => {
      choice.selected = select.value;
      void load(session);
    };
    if (choice.open) void load(session);
  }

  function restore(saved, onRetry) {
    const session = current;
    if (!session) return Promise.resolve(!saved);
    session.choice.open = Boolean(saved);
    session.details.open = session.choice.open;
    if (saved && session.figures.some(figure => figure.id === saved.id)) {
      session.choice.selected = saved.id;
      session.select.value = saved.id;
    }
    return load(session, saved, onRetry);
  }

  return {show, restore, capture:() => current?.details.open ? current.evidence : undefined};
}
