// Galerie : un clic sur une photo l'ouvre en grand ; flèches pour passer à la suivante, Échap pour fermer.
(() => {
  const shots = [...document.querySelectorAll('.shot')];
  if (!shots.length || !window.HTMLDialogElement) return;   // sans <dialog>, le lien ouvre la photo

  const box = document.createElement('dialog');
  box.className = 'lightbox';
  box.innerHTML = '<img alt=""><button type="button" class="lightbox__close" aria-label="Fermer">×</button>' +
    '<button type="button" class="lightbox__prev" aria-label="Photo précédente">‹</button>' +
    '<button type="button" class="lightbox__next" aria-label="Photo suivante">›</button>';
  document.body.appendChild(box);
  const big = box.querySelector('img');
  let current = 0;

  const show = i => {
    current = (i + shots.length) % shots.length;
    big.src = shots[current].href;
    big.alt = shots[current].querySelector('img').alt;
  };
  shots.forEach((a, i) => a.addEventListener('click', e => { e.preventDefault(); show(i); box.showModal(); }));
  box.querySelector('.lightbox__close').addEventListener('click', () => box.close());
  box.querySelector('.lightbox__prev').addEventListener('click', () => show(current - 1));
  box.querySelector('.lightbox__next').addEventListener('click', () => show(current + 1));
  box.addEventListener('click', e => { if (e.target === box) box.close(); });
  box.addEventListener('keydown', e => {
    if (e.key === 'ArrowLeft') show(current - 1);
    if (e.key === 'ArrowRight') show(current + 1);
  });
})();
