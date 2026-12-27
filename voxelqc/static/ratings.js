import {columnLabels} from "./column-labels.js";
import {identifierText} from "./chart-values.js";

export function ratingLabel(choice, choices = []) {
  if (choice == null) {
    const labels = choices.map(value => identifierText(ratingLabel(value)));
    let clear = "Unscored";
    while (labels.includes(clear)) clear += " (clear rating)";
    return clear;
  }
  if (choice.score == null) return choice.label;
  if (choice.label == null) return String(choice.score);
  return `${choice.score} — ${choice.label}`;
}

// Use both parts so an edited label cannot silently change previously saved data.
const choiceKey = choice => choice == null ? "" : JSON.stringify([choice.score, choice.label]);

export function showRatings(container, caseId, criteria, values, onChange) {
  if (!criteria.length) {
    container.replaceChildren();
    delete container.dataset.case;
    return;
  }
  let panel = container.firstElementChild;
  if (container.dataset.case !== caseId) {
    const open = panel?.open ?? false;
    panel = document.createElement("details");
    panel.open = open;
    panel.className = "layer-dropdown";
    const summary = document.createElement("summary");
    summary.textContent = "Ratings";
    const fields = document.createElement("div");
    fields.className = "layer-dropdown-panel rating-fields";
    const names = columnLabels(criteria.map(({id, name}) => [id, id, name.trim().replace(/\s+/g, " ")]));
    for (const [index, { id, choices }] of criteria.entries()) {
      const field = document.createElement("div");
      const title = document.createElement("label");
      title.textContent = names.get(id);
      const select = document.createElement("select");
      select.id = `rating-field-${index}`;
      title.htmlFor = select.id;
      const labels = choices.map(choice => identifierText(ratingLabel(choice)));
      select.append(new Option(ratingLabel(null, choices), ""));
      choices.forEach((choice, i) => select.add(new Option(labels[i], choiceKey(choice))));
      field.append(title, select);
      fields.append(field);
    }
    panel.append(summary, fields);
    container.replaceChildren(panel);
    container.dataset.case = caseId;
  }
  const selects = panel.querySelectorAll("select");
  for (const [index, { id, choices }] of criteria.entries()) {
    const select = selects[index];
    const selected = Object.hasOwn(values, id) ? values[id] : null;
    const key = choiceKey(selected);
    const old = select.querySelector("option[data-retired-rating]");
    if (old && old.value !== key) old.remove();
    if (key && ![...select.options].some(option => option.value === key)) {
      const retained = new Option(ratingLabel(selected) + " (saved)", key);
      retained.disabled = true;
      retained.dataset.retiredRating = "";
      select.add(retained);
    }
    select.value = key;
    select.onchange = () => onChange(id, choices.find(choice => choiceKey(choice) === select.value) ?? null);
  }
}
