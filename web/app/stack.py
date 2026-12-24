"""What the stack gives through environment variables: docker-compose.yml, or the values Portainer fills in there.

A setting given there wins over the one in the app, which then only shows it. Keys come from there alone. The ones saved in the
app before 2026-12-24 still work while their variable is empty, and can only be removed.
"""
import logging
import os

from pydantic import ValidationError

from .decks import DeckError

log = logging.getLogger("stack")


def read(names):
    """{name: value} of the variables {name: variable}, "" for the ones that are not set."""
    return {k: (os.environ.get(v) or "").strip() for k, v in names.items()}


def number(name, default, low, high):
    """A whole number from a variable, or the default when it is empty or can't be used."""
    text = (os.environ.get(name) or "").strip()
    if text.isdecimal() and low <= int(text) <= high: return int(text)
    if text: log.warning("%s is not used: it must be a whole number from %s to %s", name, low, high)
    return default


def words(text):
    """The parts of a list that is separated by commas or lines."""
    return list(dict.fromkeys(w.strip() for w in text.replace("\n", ",").split(",") if w.strip()))


def settings(names, model, lists=()):
    """(settings, problems) from the variables {setting: variable}, checked by the model the app's own form uses."""
    good, bad = {}, []
    for k, text in read(names).items():
        if not text: continue
        try: good[k] = getattr(model.model_validate({k: words(text) if k in lists else text}), k)
        except ValidationError as e:
            bad.append(f"{names[k]} is not used: {e.errors()[0]['msg']}")
            log.warning(bad[-1])
    return good, bad


def saved(db, name):
    return db.get_setting("secret:" + name) or ""


def public(db, stack, names):
    """Where each key comes from, never the key."""
    return {k: {"variable": v, "stack": bool(stack[k]), "saved": bool(saved(db, k))} for k, v in names.items()}


def forget(db, keys, names):
    """Removes keys that were saved in the app. New ones are not accepted there."""
    if set(keys) - set(names): raise DeckError("The app does not know that key")
    if any(v.strip() for v in keys.values()): raise DeckError("Keys are set in Portainer, as environment variables of the stack")
    for k in keys: db.set_setting("secret:" + k, "")
