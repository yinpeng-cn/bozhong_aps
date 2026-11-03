(()=>{
  const defaults={}, special={};
  function get(date,workshop=''){return {...(defaults[workshop]||{}),...(special[workshop]?.[date]||{}),date,workshop};}
  function setDateRule(workshop,date,rule){if(!special[workshop])special[workshop]={};special[workshop][date]={...(special[workshop][date]||{}),...rule};}
  function clearDateRule(workshop,date){if(special[workshop])delete special[workshop][date];}
  function setDefaultWindow(workshop,rule){defaults[workshop]={...(defaults[workshop]||{}),...rule};}
  window.BZWorkshopCalendar={get,setDateRule,clearDateRule,setDefaultWindow,defaultWindow:{},special,defaults};
})();
