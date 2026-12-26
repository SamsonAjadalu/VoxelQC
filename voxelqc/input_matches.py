"""Summarize configured links at discovery, without probing files or making new cases."""
from collections import Counter
from heapq import nsmallest

EXAMPLE_LIMIT = 3


def report_matches(task, slots, figures, timelines, assets, root):
    """Count links actually selected for each role, including shared and overridden paths."""
    def summary(kind, name, role, field, found):
        linked = Counter()
        missing_examples = []
        without_image = 0
        for item in task["cases"]:
            if asset := item.get(field, {}).get(role):
                linked[assets[asset]] += 1
            elif len(missing_examples) < EXAMPLE_LIMIT:
                missing_examples.append(item["key"])
            if kind == "timeline" and role not in item["assets"]:
                without_image += 1
        matched = linked.total()
        # A conflicting slot was excluded during discovery. Its file count is unknown.
        unused = set(found.values()) - linked.keys() if found is not None else None
        return dict(kind=kind, role=role, name=name, matched=matched, missing=len(task["cases"]) - matched,
                    linked=len(linked), shared=sum(count > 1 for count in linked.values()),
                    unlinked=len(unused) if unused is not None else None, without_image=without_image,
                    missing_examples=missing_examples,
                    unlinked_examples=nsmallest(EXAMPLE_LIMIT, (p.relative_to(root).as_posix() for p in unused or ())))

    if task["kind"] == "figure":
        for role, found in slots.items():
            label = task["options"].get(role + "_name", role.replace("figure_", "Figure "))
            yield summary("figure", label, role, "assets", found)
    for figure in task.get("supporting_figures", ()):
        role = figure["id"]
        yield summary("figure", figure["name"], role, "figures", figures.get(role))
    for role in task["timeline_paths"]:
        label = next((image["name"] for image in task.get("images", ()) if image["id"] == role),
                     task["options"].get(role + "_name", role))
        yield summary("timeline", label, role, "timelines", timelines.get(role))
