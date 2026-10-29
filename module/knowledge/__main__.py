"""python -m module.knowledge status | lookup NAME_OR_ID | pending"""
import argparse
import json
import sqlite3
import sys

from .client import KnowledgeBase

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('command', choices=['status', 'lookup', 'pending', 'request-update', 'claim-update', 'finish-update', 'update-status'])
parser.add_argument('equipment', nargs='?')
parser.add_argument('--db')
parser.add_argument('--limit', type=int, default=20)
parser.add_argument('--include-previous', action='store_true')
parser.add_argument('--control-db')
args = parser.parse_args()
try:
    knowledge = KnowledgeBase(args.db)
    if args.command in ('request-update','claim-update','finish-update','update-status'):
        from .control import UpdateControl
        control = UpdateControl(args.control_db)
        if args.command == 'request-update':
            result = control.request()
        elif args.command == 'claim-update':
            result = control.claim()
        elif args.command == 'finish-update':
            request = json.load(sys.stdin)
            result = control.finish(request['id'],request.get('error'))
        else:
            result = control.status()
    elif args.command == 'lookup':
        if not args.equipment:
            parser.error('lookup requires a canonical ID or exact equipment name')
        result = knowledge.lookup(args.equipment, args.include_previous)
    elif args.command == 'pending':
        result = knowledge.pending(args.limit)
    else:
        result = knowledge.status()
    print(json.dumps(result, ensure_ascii=False, indent=2))
except (ValueError, sqlite3.Error) as error:
    print(json.dumps({'error': str(error)}, ensure_ascii=False), file=sys.stderr)
    sys.exit(1)
