"""Inert historical journal. It blocks automation; it never grants reuse."""
from .archive_evidence import check_sensitive

METHOD='semantic-auto-carry-journal-v1'
FIELDS=('id','project_id','audit_id','task_id','canon_head_id','carry_id','attempts','status','reason','lease')


def verify(bundle, project_id):
    if not isinstance(bundle,dict) or set(bundle)!={'method',*FIELDS} or bundle.get('method')!=METHOD:
        raise ValueError('Некорректный журнал автоматических проверок')
    for key in ('id','project_id','audit_id','task_id','canon_head_id'):
        if not isinstance(bundle.get(key),str) or not bundle[key] or len(bundle[key])>128:
            raise ValueError('Некорректная область журнала')
    if (bundle['project_id']!=project_id or type(bundle['attempts']) is not int
        or not 1<=bundle['attempts']<=3 or type(bundle['lease']) is not int or bundle['lease']<0
        or bundle['status'] not in {'checking','waiting','verified','blocked'}
        or bundle['reason'] not in {None,'proof_unconfirmed','attempt_limit','source_busy','route_changed',
                                    'semantic_unconfirmed','review_stale','source_changed','facts_unconfirmed'}
        or (bundle['status']=='verified') != isinstance(bundle['carry_id'],str)
        or bundle['carry_id']=='' or (bundle['status']=='blocked' and bundle['attempts']!=3)):
        raise ValueError('Некорректное состояние журнала')
    check_sensitive(bundle)
    return True


def capture(row):
    bundle={'method':METHOD,**{key:getattr(row,key) for key in FIELDS}}
    verify(bundle,row.project_id)
    return bundle
