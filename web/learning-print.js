'use strict';

const printMaterial = document.querySelector('#print-material');
printMaterial.addEventListener('click', () => window.print());
window.addEventListener('load', async () => {
  await document.fonts.ready;
  printMaterial.disabled = false;
});
