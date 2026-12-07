def register(ctx):
    for kind in ('group', 'private'):
        o = ctx.get_plugin_config(kind, {}).get('observation', {})
        if not o.get('min_wait_seconds',10) <= o.get('default_wait_seconds',60) <= o.get('max_wait_seconds',600):
            raise ValueError('Invalid observation wait bounds')
        if o.get('max_debounce_seconds',20) < o.get('debounce_seconds',8):
            raise ValueError('Invalid debounce bounds')
