(function () {
  "use strict";

  document.addEventListener("DOMContentLoaded", function () {
    document.querySelectorAll("[data-copy-download]").forEach(function (button) {
      var container = button.closest(".download-link-tools");
      var input = container.querySelector("input");
      var status = container.querySelector('[role="status"]');
      var url = new URL(button.dataset.copyDownload, window.location.href).href;
      input.value = url;

      button.addEventListener("click", async function () {
        status.textContent = "";
        try {
          if (navigator.clipboard && window.isSecureContext) {
            await navigator.clipboard.writeText(url);
          } else {
            input.focus();
            input.select();
            if (!document.execCommand("copy")) throw new Error("Copy failed");
          }
          status.textContent = "تم نسخ الرابط";
        } catch (error) {
          input.focus();
          input.select();
          status.textContent = "تعذر النسخ تلقائياً، انسخ الرابط من الحقل.";
        }
      });
    });
  });
})();
