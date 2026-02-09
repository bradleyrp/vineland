#!/usr/bin/env python
# vim: noet:ts=4:sts=4:sw=4

yaml_document_example = """\
!document
author:
- !author
  name: Alice
  article:
  - !article
    title: SQLAlchemy 2.0
    body: An introduction to SQLAlchemy 2.0.
    created_at: '2025-10-30 10:48:56'
    media_file:
    - !media_file
      filename: sqlalchemy.png
      mime_type: image/png
      uploaded_at: '2025-10-30 10:48:56'
    comment:
    - !comment
      content: Great article!
      created_at: '2025-10-30 10:48:56'
  - !article
    title: Using DSLs
    body: Using Domain Specific Languages (DSLs)
    created_at: '2026-01-01 10:48:56'
    media_file: []
    comment: []
- !author
  name: Bob
tag:
- !tag
  name: python
- !tag
  name: databases
article_tag:
- !article_tag
  article: SQLAlchemy 2.0
  tag: python
- !article_tag
  article: Using DSLs
  tag: databases
"""
