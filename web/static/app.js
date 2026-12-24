// طباعة
document.querySelectorAll('[data-print]').forEach(b => b.onclick = () => window.print());

// حساب تكلفة التخزين فورياً (الخادم يعيد الحساب عند الإرسال)
document.querySelectorAll('form[data-cost]').forEach(f => {
  const calc = () => {
    const fee = +f.warehouse_id.selectedOptions[0].dataset.fee;
    f.querySelector('[data-total]').textContent = (fee * (+f.qty.value || 0) * (+f.days.value || 0)).toFixed(2);
  };
  f.addEventListener('input', calc);
  calc();
});

// الخريطة: تكبير وتفاصيل
const map = document.querySelector('[data-map]');
if (map) {
  let box = [0, 0, 900, 880], center = [450, 440];
  const draw = () => map.setAttribute('viewBox', box.join(' '));
  const zoom = k => {
    const w = Math.min(900, box[2] * k), h = w * 880 / 900;
    box = w === 900 ? [0, 0, 900, 880] : [center[0] - w / 2, center[1] - h / 2, w, h];
    draw();
  };
  document.querySelectorAll('[data-zoom]').forEach(b => b.onclick = () =>
    zoom({ in: 0.6, out: 1.7, reset: 100 }[b.dataset.zoom]));
  map.querySelectorAll('.pt').forEach(p => {
    const show = () => {
      center = [+p.getAttribute('cx'), +p.getAttribute('cy')];
      const info = document.querySelector('[data-mapinfo]');
      info.textContent = p.dataset.info + ' ';
      if (p.dataset.link) {
        const a = document.createElement('a');
        a.href = p.dataset.link;
        a.textContent = 'عرض ←';
        info.append(a);
      }
    };
    p.onclick = show;
    p.onfocus = show;
  });
}
