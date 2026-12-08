#!/usr/bin/env python3
"""
Applies WEBUI_ROOT_PATH changes to backend Python files and frontend config
files. The root-path-preprocess Svelte preprocessor handles most frontend path
rewrites, but SvelteKit's build optimizer can inline `base` to an empty string
inside object literals, so some layout-specific transforms are still needed here.

Usage: python3 transforms/backend-rootpath.py /path/to/upstream/clone [WEBUI_ROOT_PATH]
"""
import sys
import os
import re


TRANSFORM_ERRORS = []


def fail(filepath, message):
    """Record a stale anchor; the build fails after checking every transform."""
    print(f"  [warn] {filepath} — {message}")
    TRANSFORM_ERRORS.append((filepath, message))


def insert_import_after_future(content, import_line):
    """Insert an import line after any from __future__ imports and module docstrings."""
    pattern = r'^((?:(?:""".*?"""|\'\'\'.*?\'\'\')\n*)?(?:from __future__ import [^\n]+\n)*)'
    match = re.search(pattern, content, re.DOTALL)
    if match:
        end = match.end()
        return content[:end] + import_line + '\n' + content[end:]
    return import_line + '\n' + content


def replace_if_found(content, old, new, count=None):
    replaced = content.replace(old, new) if count is None else content.replace(old, new, count)
    return replaced, replaced != content


def must_replace(content, filepath, anchor, old, new, count=None, allow_multiple=False):
    """Replace an anchor or record a stale-anchor failure for the build."""
    if count is None and not allow_multiple and content.count(old) > 1:
        fail(filepath, f"{anchor} anchor is ambiguous ({content.count(old)} matches)")
        return content, False
    replaced, found = replace_if_found(content, old, new, count)
    if not found:
        fail(filepath, f"could not find {anchor} anchor")
        return content, False
    return replaced, True


def insert_imports(content, anchor, imports):
    """Insert import lines after the line containing anchor, matching its indent."""
    at = content.find(anchor)
    if at == -1:
        return content, False
    line_start = content.rfind('\n', 0, at) + 1
    indent = content[line_start:at]
    line_end = content.find('\n', at)
    if line_end == -1:
        return content + '\n' + ''.join(f'{indent}{line}\n' for line in imports), True
    addition = ''.join(f'{indent}{line}\n' for line in imports)
    return content[: line_end + 1] + addition + content[line_end + 1 :], True


def transform_env_py(path):
    filepath = os.path.join(path, 'backend/open_webui/env.py')
    with open(filepath, 'r') as f:
        content = f.read()

    if 'WEBUI_ROOT_PATH' in content:
        print(f"  [skip] {filepath} — WEBUI_ROOT_PATH already present")
        return

    insertion = """

####################################
# WEBUI_ROOT_PATH
####################################

# Optional URL root path prefix for reverse-proxy deployments (e.g. "/openwebui").
# Must start with a leading slash and must not end with a trailing slash.
# Leave empty to serve at the root path.
WEBUI_ROOT_PATH = os.environ.get('WEBUI_ROOT_PATH', '')
"""

    anchor_patterns = (
        "WEBUI_BUILD_HASH = os.environ.get('WEBUI_BUILD_HASH', 'dev-build')",
        "WEBUI_BUILD_HASH = os.getenv('WEBUI_BUILD_HASH', 'dev-build')",
    )
    anchored = False
    for anchor in anchor_patterns:
        if anchor in content:
            content = content.replace(anchor, anchor + insertion)
            anchored = True
            break
    if not anchored:
        fail(filepath, "could not find WEBUI_BUILD_HASH anchor")
        return

    with open(filepath, 'w') as f:
        f.write(content)
    print(f"  [done] {filepath}")


def transform_main_py(path):
    filepath = os.path.join(path, 'backend/open_webui/main.py')
    with open(filepath, 'r') as f:
        content = f.read()

    if "PathPrefixStripMiddleware" in content:
        print(f"  [skip] {filepath} — PathPrefixStripMiddleware already present")
        return

    if "    WEBUI_ROOT_PATH,\n" not in content:
        if "    LOG_FORMAT,\n" in content:
            content = content.replace(
                "    LOG_FORMAT,\n",
                "    LOG_FORMAT,\n    WEBUI_ROOT_PATH,\n",
                1,
            )
        else:
            fail(filepath, "could not find LOG_FORMAT import anchor")

    content, _ = must_replace(
        content,
        filepath,
        "app manifest",
        "        'version': VERSION,\n        'default_locale':",
        "        'version': VERSION,\n        'root_path': WEBUI_ROOT_PATH,\n        'default_locale':",
    )

    content, _ = must_replace(
        content, filepath, "manifest start_url", "'start_url': '/'", "'start_url': f'{WEBUI_ROOT_PATH}/'"
    )
    content, _ = must_replace(
        content,
        filepath,
        "manifest logo src",
        "'src': '/static/logo.png'",
        "'src': f'{WEBUI_ROOT_PATH}/static/logo.png'",
        allow_multiple=True,
    )
    content, _ = must_replace(
        content, filepath, "manifest action", "'action': '/'", "'action': f'{WEBUI_ROOT_PATH}/'"
    )

    content, _ = must_replace(
        content,
        filepath,
        "swagger js url",
        "swagger_js_url='/static/swagger-ui/swagger-ui-bundle.js'",
        "swagger_js_url=f'{WEBUI_ROOT_PATH}/static/swagger-ui/swagger-ui-bundle.js'",
    )
    content, _ = must_replace(
        content,
        filepath,
        "swagger css url",
        "swagger_css_url='/static/swagger-ui/swagger-ui.css'",
        "swagger_css_url=f'{WEBUI_ROOT_PATH}/static/swagger-ui/swagger-ui.css'",
    )
    content, _ = must_replace(
        content,
        filepath,
        "swagger favicon url",
        "swagger_favicon_url='/static/swagger-ui/favicon.png'",
        "swagger_favicon_url=f'{WEBUI_ROOT_PATH}/static/swagger-ui/favicon.png'",
    )

    # Import PathPrefixStripMiddleware at the top of the module (after any
    # docstring); anchoring on an upstream import line breaks whenever upstream
    # reshuffles its imports.
    content = insert_import_after_future(
        content, "from open_webui.utils.path_prefix_middleware import PathPrefixStripMiddleware"
    )

    # Add PathPrefixStripMiddleware as outermost middleware (added last = runs
    # first). Anchored on the '/ws' mount — placed after the CORS middleware so
    # the strip runs outside it, and stable against CORS refactors.
    ws_mount = "app.mount('/ws', socket_app)"
    content, _ = must_replace(
        content,
        filepath,
        "'/ws' mount",
        ws_mount,
        ws_mount
        + "\n\n# PathPrefixStripMiddleware must be added last so it runs first (outermost),\n"
        + "# stripping WEBUI_ROOT_PATH from incoming request paths before any other\n"
        + "# middleware or FastAPI routing processes them.\n"
        + "app.add_middleware(PathPrefixStripMiddleware)",
    )

    with open(filepath, 'w') as f:
        f.write(content)
    print(f"  [done] {filepath}")


def transform_svelte_config(path):
    filepath = os.path.join(path, 'svelte.config.js')
    if not os.path.exists(filepath):
        print(f"  [skip] {filepath} — file does not exist")
        return

    with open(filepath, 'r') as f:
        content = f.read()

    if 'rootPathPreprocess' in content:
        print(f"  [skip] {filepath} — rootPathPreprocess already present")
        return

    # 1. Add rootPathPreprocess import
    content, _ = must_replace(
        content,
        filepath,
        "vitePreprocess import",
        "import { vitePreprocess } from '@sveltejs/vite-plugin-svelte';",
        "import { vitePreprocess } from '@sveltejs/vite-plugin-svelte';\nimport { rootPathPreprocess } from './src/lib/root-path-preprocess.js';",
    )

    # 2. Add rootPathPreprocess to preprocess — handle both array and non-array forms
    #    Upstream may use: preprocess: [vitePreprocess()] or preprocess: vitePreprocess()
    if 'preprocess: [rootPathPreprocess()' not in content:
        content, applied = replace_if_found(
            content,
            "preprocess: [vitePreprocess()]",
            "preprocess: [rootPathPreprocess(), vitePreprocess()]",
        )
        if not applied:
            content, applied = replace_if_found(
                content,
                "preprocess: vitePreprocess()",
                "preprocess: [rootPathPreprocess(), vitePreprocess()]",
            )
    if 'preprocess: [rootPathPreprocess()' not in content:
        content = re.sub(
            r'preprocess:[ \t]*vitePreprocess\(\)',
            'preprocess: [rootPathPreprocess(), vitePreprocess()]',
            content,
            count=1,
        )
    if 'preprocess: [rootPathPreprocess()' not in content:
        fail(filepath, "could not find preprocess anchor; pipeline not extended")

    # 3. Add WEBUI_BASE_PATH constant before the config object
    if 'WEBUI_BASE_PATH' not in content:
        content, _ = must_replace(
            content,
            filepath,
            "config type comment",
            "/** @type {import('@sveltejs/kit').Config} */",
            "const WEBUI_BASE_PATH = process.env.WEBUI_ROOT_PATH || '';\n\n/** @type {import('@sveltejs/kit').Config} */",
        )

    # 4. Add paths.base config after adapter fallback
    #    fallback is indented with 3 tabs (inside adapter({)), closing }), with 2 tabs
    if 'paths:' not in content:
        content, _ = must_replace(
            content,
            filepath,
            "adapter fallback",
            "\t\t\tfallback: 'index.html'\n\t\t}),",
            "\t\t\tfallback: 'index.html'\n\t\t}),\n\t\tpaths: {\n\t\t\tbase: WEBUI_BASE_PATH\n\t\t},",
        )
    if 'paths:' not in content:
        print(f"  [warn] {filepath} — could not find paths config anchor; paths.base not added")

    with open(filepath, 'w') as f:
        f.write(content)
    print(f"  [done] {filepath}")


def transform_vite_config(path):
    filepath = os.path.join(path, 'vite.config.ts')
    if not os.path.exists(filepath):
        print(f"  [skip] {filepath} — file does not exist")
        return

    with open(filepath, 'r') as f:
        content = f.read()

    if 'WEBUI_ROOT_PATH' in content:
        print(f"  [skip] {filepath} — WEBUI_ROOT_PATH already present")
        return

    content, _ = must_replace(
        content,
        filepath,
        "viteStaticCopy import",
        "import { viteStaticCopy } from 'vite-plugin-static-copy';",
        "import { viteStaticCopy } from 'vite-plugin-static-copy';\n\nconst WEBUI_BASE_PATH = process.env.WEBUI_ROOT_PATH || '';",
    )

    with open(filepath, 'w') as f:
        f.write(content)
    print(f"  [done] {filepath}")


def transform_constants_ts(path):
    filepath = os.path.join(path, 'src/lib/constants.ts')
    if not os.path.exists(filepath):
        print(f"  [skip] {filepath} — file does not exist")
        return

    with open(filepath, 'r') as f:
        content = f.read()

    if 'getBasePath' in content or '__sveltekit' in content:
        print(f"  [skip] {filepath} — getBasePath already present")
        return

    getbasePath_fn = """
function getBasePath(): string {
\tif (!browser) return '';
\tfor (const key of Object.keys(globalThis as any)) {
\t\tif (key.startsWith('__sveltekit')) {
\t\t\tconst cfg = (globalThis as any)[key];
\t\t\tif (cfg?.base) return cfg.base;
\t\t}
\t}
\treturn '';
}
"""

    browser_import = "import { browser, dev } from '$app/environment';\n"

    content = browser_import + getbasePath_fn + "\n" + content

    content, _ = must_replace(
        content,
        filepath,
        "WEBUI_BASE_URL declaration",
        "export const WEBUI_BASE_URL = '';",
        "export const WEBUI_BASE_URL = browser ? (dev ? `http://${WEBUI_HOSTNAME}` : getBasePath()) : getBasePath();",
        count=1,
    )

    with open(filepath, 'w') as f:
        f.write(content)
    print(f"  [done] {filepath}")


def transform_app_html(path, root_path):
    filepath = os.path.join(path, 'src/app.html')
    if not os.path.exists(filepath):
        print(f"  [skip] {filepath} — file does not exist")
        return

    # NOTE: We intentionally do NOT transform app.html with the root path prefix.
    # SvelteKit's paths.base config already prefixes all runtime paths correctly,
    # and the Dockerfile's post-build sed pass handles any remaining bare paths
    # in the built output. Transforming app.html here would cause double-prefixing
    # (e.g., /openwebui/openwebui/static/favicon.png).
    print(f"  [skip] {filepath} — skipped to avoid double-prefixing (SvelteKit handles this)")


def transform_layout_svelte(path):
    filepath = os.path.join(path, 'src/routes/+layout.svelte')
    if not os.path.exists(filepath):
        print(f"  [skip] {filepath} — file does not exist")
        return

    with open(filepath, 'r') as f:
        content = f.read()

    socket_old = "path: '/ws/socket.io'"
    socket_new = "path: `${base}/ws/socket.io`"
    calendar_old = "'/calendar'"
    calendar_new = "`${base}/calendar`"
    changed = False

    # The preprocessor handles the socket path too, but SvelteKit's build
    # optimizer can inline `base` to an empty string inside object literals.
    if socket_new not in content:
        content, _ = must_replace(content, filepath, "socket.io path", socket_old, socket_new)
        changed = True

    # notify()'s quoted '/calendar' arg reaches goto(path) on click — a shape
    # the preprocessor deliberately leaves alone in scripts.
    if calendar_old in content:
        content = content.replace(calendar_old, calendar_new)
        changed = True
    elif calendar_new not in content:
        content, _ = must_replace(
            content, filepath, "calendar notification path", calendar_old, calendar_new
        )

    if not changed:
        print(f"  [skip] {filepath} — no changes needed")
        return

    if "import { base } from '$app/paths'" not in content:
        content, inserted = insert_imports(content, "import { ", ["import { base } from '$app/paths';"])
        if not inserted:
            fail(filepath, "could not find an import anchor")
            return

    with open(filepath, 'w') as f:
        f.write(content)
    print(f"  [done] {filepath}")


def transform_arena_model_modal(path):
    filepath = os.path.join(path, 'src/lib/components/admin/Settings/Evaluations/ArenaModelModal.svelte')
    if not os.path.exists(filepath):
        # Try alternate paths in case upstream restructures
        import glob
        matches = glob.glob(os.path.join(path, 'src/**/ArenaModelModal.svelte'), recursive=True)
        if matches:
            filepath = matches[0]
        else:
            print(f"  [skip] ArenaModelModal.svelte — file does not exist")
            return

    with open(filepath, 'r') as f:
        content = f.read()

    changed = False

    # Fix: ${WEBUI_BASE_URL}/favicon.png → ${WEBUI_BASE_URL}/static/favicon.png
    if '${WEBUI_BASE_URL}/favicon.png' in content:
        content = content.replace(
            '${WEBUI_BASE_URL}/favicon.png',
            '${WEBUI_BASE_URL}/static/favicon.png',
        )
        changed = True

    # Also fix getBasePath() form after transform_constants_ts runs
    if 'getBasePath()/favicon.png' in content:
        content = content.replace(
            'getBasePath()/favicon.png',
            'getBasePath()/static/favicon.png',
        )
        changed = True

    if not changed:
        print(f"  [skip] {filepath} — no changes needed")
        return

    with open(filepath, 'w') as f:
        f.write(content)
    print(f"  [done] {filepath}")


def transform_models_db_py(path):
    """Root-path-tolerate the model file-deletion guard.

    The frontend stores meta background/profile image file URLs base-prefixed
    (the Svelte preprocessor catch-all), so the get_model_owner_ids_by_file_id
    comparison literal must include WEBUI_ROOT_PATH to match under a root
    path. models.py does not import open_webui.env, so the import is added
    alongside the anchor replacement. WEBUI_ROOT_PATH '' makes this
    byte-identical to upstream's at the root.
    """
    filepath = os.path.join(path, 'backend/open_webui/models/models.py')
    if not os.path.exists(filepath):
        print(f"  [skip] {filepath} — file does not exist")
        return

    with open(filepath, 'r') as f:
        content = f.read()

    if "f'{WEBUI_ROOT_PATH}/api/v1/files/{file_id}/content'" in content:
        print(f"  [skip] {filepath} — background_image_url comparison already prefixed")
        return

    anchor = (
        "                        f'/api/v1/files/{file_id}/content'\n"
        "                        in (meta.get('background_image_url'), meta.get('profile_image_url'))"
    )
    replaced = (
        "                        f'{WEBUI_ROOT_PATH}/api/v1/files/{file_id}/content'\n"
        "                        in (meta.get('background_image_url'), meta.get('profile_image_url'))"
    )
    content, _ = must_replace(content, filepath, "deletion guard", anchor, replaced)

    if 'from open_webui.env import WEBUI_ROOT_PATH' not in content:
        content = insert_import_after_future(
            content, 'from open_webui.env import WEBUI_ROOT_PATH'
        )

    with open(filepath, 'w') as f:
        f.write(content)
    print(f"  [done] {filepath}")


def transform_search_router_py(path):
    """Search result urls feed goto()/Copy link in SearchModal.svelte."""
    filepath = os.path.join(path, 'backend/open_webui/routers/search.py')
    if not os.path.exists(filepath):
        return
    with open(filepath) as f:
        content = f.read()
    if 'WEBUI_ROOT_PATH' in content:
        return
    content = insert_import_after_future(content, 'from open_webui.env import WEBUI_ROOT_PATH')
    content, _ = must_replace(
        content,
        filepath,
        "append_result url",
        "url=url,\n",
        "url=f'{WEBUI_ROOT_PATH}' + url,\n",
    )
    with open(filepath, 'w') as f:
        f.write(content)
    print(f"  [done] {filepath}")


def transform_nav_leftovers(path):
    """Source-aware navigation fixes the generic preprocessor cannot infer.

    Most path comparisons are handled by root-path-preprocess.js. These are
    plain .ts modules (no Svelte preprocessor), URL values being built rather
    than compared, and expression shapes the preprocessor leaves alone.
    """
    base_import = "import { base } from '$app/paths';"
    strip_import = "import { stripBase } from '$lib/root-path.js';"
    goto_nav = "import { goto } from '$app/navigation';"
    targets = (
        (
            'src/lib/components/chat/Tabs/tabs.ts',
            "import { v4 as uuidv4 } from 'uuid';",
            (strip_import,),
            (
                ("if (url.pathname.startsWith('/workspace/functions')) return null;",
                 "if (stripBase(url).startsWith('/workspace/functions')) return null;"),
                (".test(\n\t\t\turl.pathname\n\t\t)", ".test(\n\t\t\tstripBase(url)\n\t\t)"),
                ("const path = url.pathname.replace(/\\/$/, '') || '/';",
                 "const path = stripBase(url).replace(/\\/$/, '') || '/';"),
            ),
        ),
        (
            'src/lib/components/chat/Tabs/Page.svelte',
            goto_nav,
            (strip_import,),
            (
                ("$: path = $url.pathname.replace(/\\/$/, '');",
                 "$: path = stripBase($url).replace(/\\/$/, '');"),
            ),
        ),
        (
            'src/lib/components/chat/Placeholder/folderChat.ts',
            goto_nav,
            (base_import,),
            (
                ("const href = `/c/${chat.id}`;", "const href = `${base}/c/${chat.id}`;"),
            ),
        ),
        (
            'src/lib/utils/tether.ts',
            goto_nav,
            (base_import, strip_import),
            (
                ("if (location.pathname.endsWith('/auth')) await goto('/');",
                 "if (stripBase(location).endsWith('/auth')) await goto(`${base}/`);"),
                ("void goto('/').catch((error) => complete(error.message || 'Could not open chat.'));",
                 "void goto(`${base}/`).catch((error) => complete(error.message || 'Could not open chat.'));"),
            ),
        ),
        (
            'src/routes/(app)/folders/[folderId]/+page.ts',
            "import { redirect } from '@sveltejs/kit';",
            (base_import,),
            (
                ("redirect(303, `/auth?redirect=", "redirect(303, `${base}/auth?redirect="),
                ("redirect(303, `/?error=", "redirect(303, `${base}/?error="),
            ),
        ),
        (
            'src/routes/auth/+page.svelte',
            goto_nav,
            (base_import,),
            (
                ("|| $page.url.searchParams.get('redirect') || '/';",
                 "|| $page.url.searchParams.get('redirect') || `${base}/`;"),
                ("goto(redirectPath || '/');", "goto(redirectPath || `${base}/`);"),
            ),
        ),
        (
            'src/lib/components/chat/Tabs.svelte',
            "import { beforeNavigate",
            (strip_import,),
            (
                ("decodeURIComponent(url.pathname.slice(3))",
                 "decodeURIComponent(stripBase(url).slice(3))"),
                ("tab.href?.startsWith('/workspace/')",
                 "stripBase(tab.href ?? '').startsWith('/workspace/')"),
            ),
        ),
    )
    for rel, anchor, imports, pairs in targets:
        filepath = os.path.join(path, rel)
        if not os.path.exists(filepath):
            print(f"  [skip] {filepath} — file does not exist")
            continue
        with open(filepath) as f:
            content = f.read()
        missing = [(old, new) for old, new in pairs if new not in content]
        if not missing:
            continue
        missing_imports = [line for line in imports if line not in content]
        if missing_imports:
            content, inserted = insert_imports(content, anchor, missing_imports)
            if not inserted:
                fail(filepath, f"could not find import anchor {anchor!r}")
                continue
        applied = 0
        warn = ''
        for old, new in missing:
            if old not in content:
                warn += f' {old[:44]!r}'
                continue
            content = content.replace(old, new, 1)
            applied += 1
        if warn:
            fail(filepath, f"anchor(s) not found:{warn}")
            continue
        if applied:
            with open(filepath, 'w') as f:
                f.write(content)
            print(f"  [done] {filepath}")


def transform_notes_py(path):
    """Prefix rebuilt file links in the notes migration with the root path.

    migrate_page_files writes '[name](/api/v1/files/<id>/content)' into note
    content.md, which NotePreview renders as a clickable link — root-relative,
    it 404s behind the proxy. WEBUI_ROOT_PATH '' makes this byte-identical to
    upstream's.
    """
    filepath = os.path.join(path, 'backend/open_webui/models/notes.py')
    if not os.path.exists(filepath):
        print(f"  [skip] {filepath} — file does not exist")
        return

    with open(filepath, 'r') as f:
        content = f.read()

    if 'WEBUI_ROOT_PATH' in content:
        print(f"  [skip] {filepath} — WEBUI_ROOT_PATH already present")
        return

    content, _ = must_replace(
        content,
        filepath,
        "users import",
        "from open_webui.models.users import User, UserModel, UserResponse\n",
        "from open_webui.models.users import User, UserModel, UserResponse\nfrom open_webui.env import WEBUI_ROOT_PATH\n",
        count=1,
    )

    content, _ = must_replace(
        content,
        filepath,
        "notes file href",
        "href = f'/api/v1/files/{file[\"id\"]}/content'",
        "href = f'{WEBUI_ROOT_PATH}/api/v1/files/{file[\"id\"]}/content'",
    )

    with open(filepath, 'w') as f:
        f.write(content)
    print(f"  [done] {filepath}")


def transform_chat_home_route(path):
    """Root-path-match Chat.svelte's home URL state.

    initNewChat's mainChatHref home value (consumed by the Tabs address-bar
    sync) is stored with the base prefix. The Svelte preprocessor normalizes
    the URL comparisons against it. WEBUI_ROOT_PATH '' keeps the root
    deployment byte-identical to upstream's.
    """
    filepath = os.path.join(path, 'src/lib/components/chat/Chat.svelte')
    if not os.path.exists(filepath):
        print(f"  [skip] {filepath} — file does not exist")
        return

    with open(filepath, 'r') as f:
        content = f.read()

    main_old = "mainChatHref = '/';\n\t\tif (url?.pathname === '/') {"
    main_new = "mainChatHref = `${base}/`;\n\t\tif (url?.pathname === '/') {"
    goto_old = "goto(`/${search}`)"
    goto_new = "goto(`${base}/${search}`)"
    needs_main = main_new not in content
    needs_goto = goto_new not in content
    if not needs_main and not needs_goto:
        print(f"  [skip] {filepath} — home route already base-matched")
        return

    if "import { base } from '$app/paths'" not in content:
        content, inserted = insert_imports(
            content,
            "import { goto, beforeNavigate, afterNavigate } from '$app/navigation';",
            ["import { base } from '$app/paths';"],
        )
        if not inserted:
            fail(filepath, "could not find $app/navigation import anchor")
            return

    if needs_main:
        content, _ = must_replace(
            content, filepath, "mainChatHref home init", main_old, main_new
        )
    if needs_goto:
        content, _ = must_replace(
            content, filepath, "temporary-chat toggle goto", goto_old, goto_new
        )

    with open(filepath, 'w') as f:
        f.write(content)
    print(f"  [done] {filepath}")


def transform_markdown_note_links(path):
    """Prefix in-app markdown note/chat link goto() calls with the base path.

    MarkdownInlineTokens/NoteLinkToken intercept root-relative URLs built from
    markdown hrefs (url.pathname.startsWith('/notes/' | '/c/' | '/channels/'))
    and call goto(url.pathname + ...) — a variable-arg goto the Svelte
    preprocessor cannot rewrite. SvelteKit requires base-prefixed goto paths,
    so `${base}` is added. NoteEditor's equivalent goto uses $page.url (already
    base-included) and must not be touched.
    """
    targets = (
        'src/lib/components/chat/Messages/Markdown/MarkdownInlineTokens.svelte',
        'src/lib/components/chat/Messages/Markdown/MarkdownInlineTokens/NoteLinkToken.svelte',
    )
    for rel in targets:
        filepath = os.path.join(path, rel)
        if not os.path.exists(filepath):
            print(f"  [skip] {filepath} — file does not exist")
            continue

        with open(filepath, 'r') as f:
            content = f.read()

        if 'base}${url.pathname' in content:
            print(f"  [skip] {filepath} — goto already base-prefixed")
            continue

        content, count = re.subn(
            r'\bgoto\(\s*url\.pathname((?:\s*\+\s*url\.(?:search|hash))*)\s*\)',
            lambda m: 'goto(`${base}${url.pathname}'
            + ''.join(
                '${' + part + '}'
                for part in re.findall(r'url\.(?:search|hash)', m.group(1))
            )
            + '`)',
            content,
        )
        if count == 0:
            fail(filepath, "goto(url.pathname...) anchor not found")
            continue

        if "import { base } from '$app/paths'" not in content:
            content, inserted = insert_imports(
                content,
                "import { goto } from '$app/navigation';",
                ["import { base } from '$app/paths';"],
            )
            if not inserted:
                fail(filepath, "could not find $app/navigation goto import")
                continue

        with open(filepath, 'w') as f:
            f.write(content)
        print(f"  [done] {filepath}")


def transform_auths_logout_redirect(path):
    """Prefix getLogoutRedirectUrl()'s '/auth' URLs with the root path.

    Upstream moved the post-signout redirect into a shared helper that builds
    URLs with new URL('/auth...') — a plain .ts module the Svelte preprocessor
    never sees, so it needs an explicit WEBUI_BASE_URL prefix here.
    """
    filepath = os.path.join(path, 'src/lib/apis/auths/index.ts')
    if not os.path.exists(filepath):
        print(f"  [skip] {filepath} — file does not exist")
        return

    with open(filepath, 'r') as f:
        content = f.read()

    if 'getLogoutRedirectUrl' not in content:
        print(f"  [skip] {filepath} — getLogoutRedirectUrl not present")
        return

    if 'WEBUI_BASE_URL' in content:
        print(f"  [skip] {filepath} — WEBUI_BASE_URL already present")
        return

    replacements = (
        (
            "const logoutUrl = new URL('/auth?state=logout', window.location.origin);",
            "const logoutUrl = new URL(`${WEBUI_BASE_URL}/auth?state=logout`, window.location.origin);",
        ),
        (
            "const postLogoutUrl = new URL('/auth', window.location.origin);",
            "const postLogoutUrl = new URL(`${WEBUI_BASE_URL}/auth`, window.location.origin);",
        ),
        (
            "if (url.origin === window.location.origin && url.pathname === '/auth') {",
            "if (url.origin === window.location.origin && url.pathname === `${WEBUI_BASE_URL}/auth`) {",
        ),
        (
            "configuredPostLogoutUrl.pathname === '/auth'",
            "configuredPostLogoutUrl.pathname === `${WEBUI_BASE_URL}/auth`",
        ),
    )

    replaced = 0
    for old, new in replacements:
        if old in content:
            content = content.replace(old, new, 1)
            replaced += 1
        else:
            fail(filepath, f"anchor not found: {old[:56]}...")

    if replaced == 0:
        return

    # Extend the existing $lib/constants import with WEBUI_BASE_URL
    import_match = re.search(r"import \{ ([^}]+) \} from '\$lib/constants';", content)
    if import_match and 'WEBUI_BASE_URL' not in import_match.group(1):
        names = import_match.group(1)
        content = content.replace(
            import_match.group(0),
            f"import {{ {names}, WEBUI_BASE_URL }} from '$lib/constants';",
            1,
        )
    elif not import_match:
        fail(filepath, "could not find $lib/constants import")
        return

    with open(filepath, 'w') as f:
        f.write(content)
    print(f"  [done] {filepath}")


def transform_terminals_py(path):
    """Prefix the machines port-proxy Location and in-page rewrite prefix.

    routers/machines.py rebuilds client-facing redirect Location headers from
    request.url.path, which PathPrefixStripMiddleware has already stripped of
    WEBUI_ROOT_PATH. The same port_prefix value feeds _port_browser_html's
    in-page link/fetch rewriter (config.prefix), so prefixing the port_prefix
    computation keeps both consistent. WEBUI_ROOT_PATH '' makes this
    byte-identical to upstream's at the root.
    """
    filepath = os.path.join(path, 'backend/open_webui/routers/machines.py')
    if not os.path.exists(filepath):
        print(f"  [skip] {filepath} — file does not exist")
        return

    with open(filepath, 'r') as f:
        content = f.read()

    if 'WEBUI_ROOT_PATH' in content:
        print(f"  [skip] {filepath} — WEBUI_ROOT_PATH already present")
        return

    port_anchor = "port_prefix = request.url.path[: request.url.path.index('/proxy/') + len(port_match[0]) + 1]"
    if port_anchor not in content:
        print(f"  [skip] {filepath} — terminal port-proxy Location rebuild not present")
        return

    content = insert_import_after_future(
        content, 'from open_webui.env import WEBUI_ROOT_PATH'
    )

    content = content.replace(
        port_anchor,
        "port_prefix = f'{WEBUI_ROOT_PATH}' + request.url.path[: request.url.path.index('/proxy/') + len(port_match[0]) + 1]",
        1,
    )

    with open(filepath, 'w') as f:
        f.write(content)
    print(f"  [done] {filepath}")


def transform_tabs_history_paths(path):
    """Normalize the tab history's first-path-segment comparison."""
    filepath = os.path.join(path, 'src/lib/components/chat/Tabs.svelte')
    if not os.path.exists(filepath):
        print(f"  [skip] {filepath} — file does not exist")
        return

    with open(filepath, 'r') as f:
        content = f.read()

    old = "active.href?.split('/')[1] === location.pathname.split('/')[1]"
    if old not in content:
        print(f"  [skip] {filepath} — tab history comparison already root-path aware")
        return

    content = content.replace(
        old,
        "active.href && stripBase(new URL(active.href, location.origin)).split('/')[1] === stripBase(location).split('/')[1]",
        1,
    )

    strip_import = "import { stripBase } from '$lib/root-path.js';"
    if strip_import not in content:
        content, inserted = insert_imports(content, "import { beforeNavigate", [strip_import])
        if not inserted:
            fail(filepath, "could not find $app/navigation import anchor")
            return

    with open(filepath, 'w') as f:
        f.write(content)
    print(f"  [done] {filepath}")


def transform_resource_links(path):
    """Prefix runtime resource links built in plain TypeScript."""
    filepath = os.path.join(path, 'src/lib/utils/index.ts')
    if not os.path.exists(filepath):
        print(f"  [skip] {filepath} — file does not exist")
        return

    with open(filepath, 'r') as f:
        content = f.read()

    if 'export function resourceLink(' not in content:
        print(f"  [skip] {filepath} — resource links not present")
        return

    if '${WEBUI_BASE_URL}${path}' in content:
        print(f"  [skip] {filepath} — resource links already base-prefixed")
        return

    content, _ = must_replace(
        content,
        filepath,
        "resourceLink return",
        "\treturn query.size ? `${path}?${query}` : path;",
        "\treturn query.size ? `${WEBUI_BASE_URL}${path}?${query}` : `${WEBUI_BASE_URL}${path}`;",
    )

    with open(filepath, 'w') as f:
        f.write(content)
    print(f"  [done] {filepath}")


def transform_settings_routes(path):
    """Root-path-prefix settings navigation and normalize settings parsing."""
    filepath = os.path.join(path, 'src/lib/utils/settings-routes.ts')
    if not os.path.exists(filepath):
        print(f"  [skip] {filepath} — file does not exist")
        return

    with open(filepath, 'r') as f:
        content = f.read()

    if '${base}/settings/' in content:
        print(f"  [skip] {filepath} — settings routes already root-path aware")
        return

    content = "import { base } from '$app/paths';\n" + content

    content, _ = must_replace(
        content,
        filepath,
        "settingsPath return",
        "export const settingsPath = (tab: string) =>\n\t`/settings/${SETTINGS_SLUGS[tab] ?? SETTINGS_SLUGS.general}`;",
        "export const settingsPath = (tab: string) =>\n\t`${base}/settings/${SETTINGS_SLUGS[tab] ?? SETTINGS_SLUGS.general}`;",
    )

    content, _ = must_replace(
        content,
        filepath,
        "parseSettingsPath pathname",
        "\tconst match = pathname.match(/^\\/settings(?:\\/(.*?))?\\/?$/);",
        "\tconst path = base && pathname.startsWith(`${base}/`) ? pathname.slice(base.length) : pathname;\n"
        "\tconst match = path.match(/^\\/settings(?:\\/(.*?))?\\/?$/);",
    )

    with open(filepath, 'w') as f:
        f.write(content)
    print(f"  [done] {filepath}")


def main():
    if len(sys.argv) < 2:
        print(f"Usage: {sys.argv[0]} /path/to/upstream/clone [WEBUI_ROOT_PATH]")
        sys.exit(1)

    clone_path = sys.argv[1]
    root_path = sys.argv[2] if len(sys.argv) > 2 else ''
    print(f"Applying backend root path transforms to {clone_path} (root_path={root_path!r})...")

    transform_env_py(clone_path)
    transform_main_py(clone_path)
    transform_models_db_py(clone_path)
    transform_svelte_config(clone_path)
    transform_vite_config(clone_path)
    transform_constants_ts(clone_path)
    transform_arena_model_modal(clone_path)
    transform_layout_svelte(clone_path)
    transform_chat_home_route(clone_path)
    transform_markdown_note_links(clone_path)
    transform_auths_logout_redirect(clone_path)
    transform_nav_leftovers(clone_path)
    transform_tabs_history_paths(clone_path)
    transform_resource_links(clone_path)
    transform_settings_routes(clone_path)
    transform_notes_py(clone_path)
    transform_search_router_py(clone_path)
    transform_terminals_py(clone_path)
    transform_app_html(clone_path, root_path)

    if TRANSFORM_ERRORS:
        print(f"Failed: {len(TRANSFORM_ERRORS)} transform anchor(s) need updating.")
        sys.exit(1)
    print("Done.")


if __name__ == '__main__':
    main()