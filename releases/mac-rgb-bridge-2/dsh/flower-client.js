// DSH desktop client entry. Only window presence and visible session IDs leave the page.
window.__ModuleLoader__.load({
  id: 'rotating-flower-dsh',
  factory: () => ({
    inject: ['sessions'],
    apply(ctx) {
      ctx.effect(() => {
        const page = crypto.randomUUID();
        let seq = 0;
        let last = null;
        const send = visible => fetch('api/rotating-flower-view', {
          method: 'POST', headers: {'content-type': 'application/json'},
          body: JSON.stringify({page, seq: ++seq, visible}),
        });
        function report(force = false) {
          const list = ctx.sessions.list.getSnapshot();
          if (list.phase !== 'ready') return;
          const visible = document.hasFocus() && document.visibilityState === 'visible'
            ? list.ids.filter(id => list.byId[id]?.retainedBy.mainView > 0)
            : [];
          const key = JSON.stringify(visible);
          if (!force && key === last) return;
          last = key;
          void send(visible)
            .catch(() => { last = null; });
        }
        const update = () => report();
        const off = ctx.sessions.list.subscribe(update);
        window.addEventListener('focus', update);
        window.addEventListener('blur', update);
        document.addEventListener('visibilitychange', update);
        const timer = setInterval(() => report(true), 2000);
        report(true);
        return () => {
          clearInterval(timer);
          off();
          window.removeEventListener('focus', update);
          window.removeEventListener('blur', update);
          document.removeEventListener('visibilitychange', update);
          void send([]).catch(() => {});
        };
      });
    },
  }),
});
