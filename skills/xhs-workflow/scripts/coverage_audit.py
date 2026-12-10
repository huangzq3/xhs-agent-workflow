"""Evidence-first field coverage classification. No platform calls or mutation."""
STAGES = ('ui', 'response', 'raw', 'normalized', 'report')


def classify(row, scope):
    if any(not scope.get(k) or row.get(k) != scope[k] for k in ('account_id', 'note_id', 'surface', 'window_id')):
        return 'scope_mismatch'
    checks = row.get('checks', {})
    def state(stage):
        item = checks.get(stage, {})
        if not item.get('evidence_ref') or item.get('state') not in ('present', 'absent'):
            return 'unknown'
        return item['state']
    s = {stage: state(stage) for stage in STAGES}
    if s['report'] == 'present':
        return 'captured' if s['raw'] == s['normalized'] == 'present' else 'unverified_lineage'
    if s['normalized'] == 'present' and s['report'] == 'absent':
        return 'report_loss'
    if s['raw'] == 'present' and s['normalized'] == 'absent':
        return 'normalization_loss'
    if s['raw'] == 'present':
        return 'collected_downstream_unknown'
    if 'present' in (s['ui'], s['response']):
        if s['raw'] == 'absent':
            return 'collection_gap'
        return 'source_present_capture_unknown'
    if s['ui'] == s['response'] == 'absent' and row.get('discovery_complete') is True and row.get('discovery_evidence_ref'):
        return 'not_observed_in_checked_scope'
    return 'unknown'


def platform_comparison(app, pc):
    present = {'captured', 'unverified_lineage', 'report_loss', 'normalization_loss', 'collected_downstream_unknown', 'collection_gap', 'source_present_capture_unknown'}
    if app in present and pc in present:
        return 'both_have_evidence'
    if app in present and pc == 'not_observed_in_checked_scope':
        return 'difference_in_checked_scope_only'
    if pc in present and app == 'not_observed_in_checked_scope':
        return 'difference_in_checked_scope_only'
    return 'unverified'
