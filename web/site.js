// Header gets a hairline once the page scrolls.
(function () {
  var head = document.querySelector(".site-head");
  if (!head) return;
  function onScroll() { head.classList.toggle("scrolled", window.scrollY > 8); }
  onScroll();
  window.addEventListener("scroll", onScroll, { passive: true });
})();
