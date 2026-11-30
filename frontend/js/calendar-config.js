(()=>{
  const defaults = {}, special = {};
  let templates = [];
  function setTemplates(rows) {
    templates = rows.filter(row => row.active && row.shifts?.length).sort((a,b) =>
      String(b.effective).localeCompare(String(a.effective)) || String(b.id).localeCompare(String(a.id)));
  }
  function templateFor(workshop, date) {
    if (!workshop || ['待配置','全厂','全厂共享','—'].includes(workshop)) return null;
    const effective = item => !item.effective || item.effective <= date;
    return templates.find(t => t.scope === workshop && effective(t))
      || templates.find(t => t.scope === '全厂' && effective(t));
  }
  function get(date, workshop='') {
    const template = templateFor(workshop, date), periods = template?.shifts || [];
    const base = periods.length ? {start:periods[0].start, end:periods[periods.length-1].end,
      available:true, type:'normal', label:template.name, periods} : defaults[workshop] || {};
    return {...base, ...special[workshop]?.[date], date, workshop};
  }
  function setDateRule(workshop,date,rule){if(!special[workshop])special[workshop]={};special[workshop][date]={...(special[workshop][date]||{}),...rule};}
  function clearDateRule(workshop,date){if(special[workshop])delete special[workshop][date];}
  function setDefaultWindow(workshop,rule){defaults[workshop]={...(defaults[workshop]||{}),...rule};}
  window.BZWorkshopCalendar={get,templateFor,setTemplates,setDateRule,clearDateRule,setDefaultWindow,defaultWindow:{},special,defaults};
})();
