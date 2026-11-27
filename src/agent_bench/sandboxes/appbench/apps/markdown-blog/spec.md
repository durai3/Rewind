# Markdown Blog

| Method | Path | Body | Success | Errors |
|---|---|---|---|---|
| POST | `/posts` | `{"title": str, "body": str}` | 201 `{"slug": str, "title": str}` | 422 if the title is not 1-120 characters (after trimming) or the body is blank |
| GET | `/posts` | | 200: list of `{"slug", "title"}`, newest first | |
| GET | `/posts/{slug}` | | 200 HTML page (`text/html`) | 404 if unknown |

**Slugs**: lowercase the title, replace every run of characters that are not `a-z` or `0-9` with one `-`,
and trim `-` from both ends (`"Hello, World!"` becomes `hello-world`). If the slug is taken, append `-2`, `-3`, ...

**Rendering** (`GET /posts/{slug}`): the page contains `<h1>` with the title, then the body where
- blank lines separate paragraphs, each wrapped in `<p>...</p>`;
- `**text**` becomes `<strong>text</strong>`, `*text*` becomes `<em>text</em>`, `` `text` `` becomes `<code>text</code>`.

**Safety**: titles and bodies are untrusted. Escape HTML first, then apply the formatting above, so any
`<script>` an author writes shows as text.
