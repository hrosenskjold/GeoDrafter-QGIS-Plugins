#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Henrik Rosenskjold (GISkon)
"""Write plugins.xml: a QGIS plugin repository for plugins that are not in the official catalogue.

    python3 tools/make_plugins_xml.py geodrafter_catchment [name ...]

In QGIS: Plugins > Manage and Install Plugins > Settings > Add..., with the address of the file
(REPOSITORY_URL below). The zips (tools/build_zip.py) are files of the release ZIP_RELEASE of the
public repository, uploaded as <name>.zip (without the version).
"""

import os
import sys
from xml.sax.saxutils import escape, quoteattr

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from geodrafter_common.metadata import check_metadata, read_metadata  # noqa: E402

PUBLIC_URL = "https://github.com/hrosenskjold/GeoDrafter-QGIS-Plugins"
ZIP_RELEASE = "plugin-repo"
REPOSITORY_URL = "https://raw.githubusercontent.com/hrosenskjold/GeoDrafter-QGIS-Plugins/main/plugins.xml"
FIELDS = (("description", "description"), ("about", "about"), ("version", "version"),
          ("qgis_minimum_version", "qgisMinimumVersion"), ("qgis_maximum_version", "qgisMaximumVersion"),
          ("homepage", "homepage"), ("author_name", "author"), ("email", "email"), ("tracker", "tracker"),
          ("repository", "repository"), ("tags", "tags"), ("experimental", "experimental"),
          ("deprecated", "deprecated"), ("changelog", "changelog"))


def entry(name):
    meta = read_metadata(os.path.join(ROOT, "plugins", name))
    problems = check_metadata(meta)
    if problems:
        raise SystemExit("%s: metadata problems:\n  %s" % (name, "\n  ".join(problems)))
    # QGIS takes the plugin folder from the file name up to its first dot, so no version in it
    zip_name = "%s.zip" % name
    lines = ["  <pyqgis_plugin name=%s version=%s plugin_id=%s>"
             % (quoteattr(meta["name"]), quoteattr(meta["version"]), quoteattr(name))]
    for tag, key in FIELDS:
        lines.append("    <%s>%s</%s>" % (tag, escape(meta.get(key, "")), tag))
    lines.append("    <file_name>%s</file_name>" % zip_name)
    lines.append("    <download_url>%s/releases/download/%s/%s</download_url>"
                 % (PUBLIC_URL, ZIP_RELEASE, zip_name))
    lines.append("  </pyqgis_plugin>")
    return "\n".join(lines)


def main(names):
    if not names:
        raise SystemExit(__doc__)
    entries = "\n".join(entry(n) for n in names)
    text = "<?xml version='1.0' encoding='UTF-8'?>\n<plugins>\n%s\n</plugins>\n" % entries
    with open(os.path.join(ROOT, "plugins.xml"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    print("plugins.xml:", ", ".join(names))


if __name__ == "__main__":
    main(sys.argv[1:])
