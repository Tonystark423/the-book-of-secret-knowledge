#!/usr/bin/env python3
"""
IP Management System
Manage, categorize, and query your IP addresses from the command line.
"""

import argparse
import ipaddress
import json
import os
import sys
from datetime import datetime

DB_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ip_database.json")


DEFAULT_CATEGORIES = ["stark-financial"]


def load_db():
    if not os.path.exists(DB_FILE):
        return {"entries": [], "categories": list(DEFAULT_CATEGORIES)}
    with open(DB_FILE, "r") as f:
        db = json.load(f)
    # Ensure legacy DBs get the categories field
    if "categories" not in db:
        db["categories"] = list(DEFAULT_CATEGORIES)
    return db


def save_db(db):
    with open(DB_FILE, "w") as f:
        json.dump(db, f, indent=2)


def parse_ip(ip_str):
    """Parse and validate an IP address or CIDR network."""
    try:
        return str(ipaddress.ip_address(ip_str)), "host"
    except ValueError:
        pass
    try:
        net = ipaddress.ip_network(ip_str, strict=False)
        return str(net), "network"
    except ValueError:
        print(f"Error: '{ip_str}' is not a valid IP address or CIDR network.")
        sys.exit(1)


def find_entry(db, ip):
    for entry in db["entries"]:
        if entry["ip"] == ip:
            return entry
    return None


def cmd_add(args):
    ip, kind = parse_ip(args.ip)
    db = load_db()

    if find_entry(db, ip):
        print(f"Entry '{ip}' already exists. Use 'update' to modify it.")
        sys.exit(1)

    cat = args.category or "uncategorized"
    entry = {
        "ip": ip,
        "type": kind,
        "label": args.label or "",
        "category": cat,
        "tags": args.tags or [],
        "notes": args.notes or "",
        "added": datetime.utcnow().isoformat(),
    }
    db["entries"].append(entry)
    if cat not in db["categories"]:
        db["categories"].append(cat)
    save_db(db)
    print(f"Added: {ip}  [{entry['category']}]  {entry['label']}")


def cmd_remove(args):
    ip, _ = parse_ip(args.ip)
    db = load_db()
    before = len(db["entries"])
    db["entries"] = [e for e in db["entries"] if e["ip"] != ip]
    if len(db["entries"]) == before:
        print(f"No entry found for '{ip}'.")
        sys.exit(1)
    save_db(db)
    print(f"Removed: {ip}")


def cmd_update(args):
    ip, _ = parse_ip(args.ip)
    db = load_db()
    entry = find_entry(db, ip)
    if not entry:
        print(f"No entry found for '{ip}'. Use 'add' to create it.")
        sys.exit(1)

    if args.label is not None:
        entry["label"] = args.label
    if args.category is not None:
        entry["category"] = args.category
        if args.category not in db["categories"]:
            db["categories"].append(args.category)
    if args.tags is not None:
        entry["tags"] = args.tags
    if args.notes is not None:
        entry["notes"] = args.notes
    entry["updated"] = datetime.utcnow().isoformat()

    save_db(db)
    print(f"Updated: {ip}")


def cmd_show(args):
    ip, _ = parse_ip(args.ip)
    db = load_db()
    entry = find_entry(db, ip)
    if not entry:
        print(f"No entry found for '{ip}'.")
        sys.exit(1)

    _print_entry(entry, verbose=True)

    # Extra network info for CIDR blocks
    if entry["type"] == "network":
        net = ipaddress.ip_network(ip)
        print(f"  Network address : {net.network_address}")
        print(f"  Broadcast       : {net.broadcast_address}")
        print(f"  Netmask         : {net.netmask}")
        print(f"  Num hosts       : {net.num_addresses}")


def cmd_list(args):
    db = load_db()
    entries = db["entries"]

    if args.category:
        entries = [e for e in entries if e["category"] == args.category]
    if args.tag:
        entries = [e for e in entries if args.tag in e.get("tags", [])]
    if args.type:
        entries = [e for e in entries if e["type"] == args.type]

    if not entries:
        print("No entries found.")
        return

    # Column widths
    col_ip = max(len(e["ip"]) for e in entries)
    col_cat = max(len(e["category"]) for e in entries)
    col_label = max((len(e["label"]) for e in entries), default=5)

    header = f"{'IP':<{col_ip}}  {'TYPE':<7}  {'CATEGORY':<{col_cat}}  {'LABEL':<{col_label}}  TAGS"
    print(header)
    print("-" * len(header))
    for e in entries:
        tags = ", ".join(e.get("tags", []))
        print(f"{e['ip']:<{col_ip}}  {e['type']:<7}  {e['category']:<{col_cat}}  {e['label']:<{col_label}}  {tags}")

    print(f"\nTotal: {len(entries)}")


def cmd_search(args):
    db = load_db()
    query = args.query.lower()
    results = []

    for e in db["entries"]:
        searchable = " ".join([
            e["ip"], e["label"], e["category"], e["notes"],
            " ".join(e.get("tags", []))
        ]).lower()
        if query in searchable:
            results.append(e)

    # Also check if query is an IP contained in a network
    try:
        query_ip = ipaddress.ip_address(args.query)
        for e in db["entries"]:
            if e["type"] == "network" and e not in results:
                if query_ip in ipaddress.ip_network(e["ip"]):
                    results.append(e)
    except ValueError:
        pass

    if not results:
        print("No matches found.")
        return

    for e in results:
        _print_entry(e)


def cmd_import(args):
    if not os.path.exists(args.file):
        print(f"File not found: {args.file}")
        sys.exit(1)

    with open(args.file) as f:
        lines = [l.strip() for l in f if l.strip() and not l.startswith("#")]

    db = load_db()
    added = 0
    skipped = 0
    for line in lines:
        parts = line.split(None, 1)
        ip_str = parts[0]
        label = parts[1] if len(parts) > 1 else ""

        try:
            ip, kind = parse_ip(ip_str)
        except SystemExit:
            print(f"  Skipping invalid: {ip_str}")
            skipped += 1
            continue

        if find_entry(db, ip):
            skipped += 1
            continue

        db["entries"].append({
            "ip": ip,
            "type": kind,
            "label": label,
            "category": args.category or "imported",
            "tags": args.tags or [],
            "notes": "",
            "added": datetime.utcnow().isoformat(),
        })
        added += 1

    save_db(db)
    print(f"Imported {added} entries, skipped {skipped}.")


def cmd_export(args):
    db = load_db()
    entries = db["entries"]

    if args.category:
        entries = [e for e in entries if e["category"] == args.category]

    if args.format == "json":
        print(json.dumps(entries, indent=2))
    else:
        for e in entries:
            label = f"  # {e['label']}" if e['label'] else ""
            print(f"{e['ip']}{label}")


def cmd_categories(args):
    db = load_db()
    if args.action == "list":
        counts = {c: 0 for c in db["categories"]}
        for e in db["entries"]:
            counts[e["category"]] = counts.get(e["category"], 0) + 1
        print(f"{'CATEGORY':<25} ENTRIES")
        print("-" * 35)
        for cat in sorted(counts):
            print(f"{cat:<25} {counts[cat]}")
    elif args.action == "add":
        if args.name in db["categories"]:
            print(f"Category '{args.name}' already exists.")
        else:
            db["categories"].append(args.name)
            save_db(db)
            print(f"Category '{args.name}' added.")
    elif args.action == "remove":
        if args.name not in db["categories"]:
            print(f"Category '{args.name}' not found.")
            sys.exit(1)
        in_use = any(e["category"] == args.name for e in db["entries"])
        if in_use:
            print(f"Category '{args.name}' is in use by existing entries. Reassign them first.")
            sys.exit(1)
        db["categories"].remove(args.name)
        save_db(db)
        print(f"Category '{args.name}' removed.")


def cmd_stats(args):
    db = load_db()
    entries = db["entries"]
    if not entries:
        print("No entries.")
        return

    categories = {}
    types = {"host": 0, "network": 0}
    for e in entries:
        categories[e["category"]] = categories.get(e["category"], 0) + 1
        types[e["type"]] = types.get(e["type"], 0) + 1

    print(f"Total entries : {len(entries)}")
    print(f"  Hosts        : {types.get('host', 0)}")
    print(f"  Networks     : {types.get('network', 0)}")
    # Merge known categories (even if empty)
    for cat in db.get("categories", []):
        categories.setdefault(cat, 0)

    print("\nBy category:")
    for cat, count in sorted(categories.items(), key=lambda x: -x[1]):
        print(f"  {cat:<20} {count}")


def _print_entry(entry, verbose=False):
    tags = ", ".join(entry.get("tags", []))
    print(f"IP       : {entry['ip']}  ({entry['type']})")
    print(f"Label    : {entry['label'] or '-'}")
    print(f"Category : {entry['category']}")
    print(f"Tags     : {tags or '-'}")
    if verbose:
        print(f"Notes    : {entry['notes'] or '-'}")
        print(f"Added    : {entry['added']}")
        if "updated" in entry:
            print(f"Updated  : {entry['updated']}")
    print()


def main():
    parser = argparse.ArgumentParser(
        description="IP Management System — manage and query your IP addresses.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  %(prog)s add 192.168.1.1 --label "Home router" --category lan
  %(prog)s add 10.0.0.0/8 --label "Internal network" --category internal
  %(prog)s list
  %(prog)s list --category lan
  %(prog)s list --tag vpn
  %(prog)s search "router"
  %(prog)s search 192.168.1.50       # finds networks containing this IP
  %(prog)s show 192.168.1.1
  %(prog)s update 192.168.1.1 --label "Gateway" --tags lan vpn
  %(prog)s remove 192.168.1.1
  %(prog)s import ips.txt --category servers
  %(prog)s export --format json
  %(prog)s stats
""",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # add
    p = sub.add_parser("add", help="Add an IP or network")
    p.add_argument("ip", help="IP address or CIDR (e.g. 192.168.1.1 or 10.0.0.0/8)")
    p.add_argument("--label", help="Human-readable label")
    p.add_argument("--category", help="Category (e.g. lan, wan, vpn, servers)")
    p.add_argument("--tags", nargs="+", metavar="TAG", help="One or more tags")
    p.add_argument("--notes", help="Free-form notes")

    # remove
    p = sub.add_parser("remove", help="Remove an entry")
    p.add_argument("ip")

    # update
    p = sub.add_parser("update", help="Update an existing entry")
    p.add_argument("ip")
    p.add_argument("--label")
    p.add_argument("--category")
    p.add_argument("--tags", nargs="+", metavar="TAG")
    p.add_argument("--notes")

    # show
    p = sub.add_parser("show", help="Show details for a single entry")
    p.add_argument("ip")

    # list
    p = sub.add_parser("list", help="List all entries (with optional filters)")
    p.add_argument("--category", help="Filter by category")
    p.add_argument("--tag", help="Filter by tag")
    p.add_argument("--type", choices=["host", "network"], help="Filter by type")

    # search
    p = sub.add_parser("search", help="Search entries by keyword or IP membership")
    p.add_argument("query", help="Search term or IP address")

    # import
    p = sub.add_parser("import", help="Import IPs from a text file (one IP per line)")
    p.add_argument("file", help="Path to text file")
    p.add_argument("--category", default="imported")
    p.add_argument("--tags", nargs="+", metavar="TAG")

    # export
    p = sub.add_parser("export", help="Export entries to stdout")
    p.add_argument("--format", choices=["text", "json"], default="text")
    p.add_argument("--category", help="Filter by category")

    # categories
    p = sub.add_parser("categories", help="Manage known categories")
    cat_sub = p.add_subparsers(dest="action", required=True)
    cat_sub.add_parser("list", help="List all categories with entry counts")
    p_add = cat_sub.add_parser("add", help="Add a new category")
    p_add.add_argument("name")
    p_rem = cat_sub.add_parser("remove", help="Remove an empty category")
    p_rem.add_argument("name")

    # stats
    sub.add_parser("stats", help="Show statistics")

    args = parser.parse_args()
    {
        "add": cmd_add,
        "remove": cmd_remove,
        "update": cmd_update,
        "show": cmd_show,
        "list": cmd_list,
        "search": cmd_search,
        "import": cmd_import,
        "export": cmd_export,
        "categories": cmd_categories,
        "stats": cmd_stats,
    }[args.command](args)


if __name__ == "__main__":
    main()
