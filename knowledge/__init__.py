"""Manhattan's knowledge base: the read-only gateway, and the operator's own document folders.

Deliberately bare, unlike its sibling packages. ``knowledge.tools`` reaches the
whole gateway, so re-exporting it here would make importing this package open an
index and look for Grimoire. The dispatcher is built on first use instead, which
keeps a broken Grimoire a tool failure rather than a startup crash.
"""
