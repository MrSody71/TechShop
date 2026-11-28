/* График повторяет серверные таблицы; расчёты регрессии выполняет Python. */
(() => {
  "use strict";
  const canvas = document.getElementById("sales-chart");
  const status = document.getElementById("chart-status");
  if (!canvas || typeof Chart === "undefined") return;
  const readRows = (id) => Array.from(document.querySelectorAll(`#${id} tbody tr`), row => ({
    day: row.dataset.day,
    units: row.dataset.units === "" ? null : Number(row.dataset.units)
  }));
  const history = readRows("history-table");
  const forecast = readRows("prediction-table");
  // null создаёт разрыв линии и никогда не изображается как подтверждённый ноль.
  const labels = [...history, ...forecast].map(row => row.day);
  try {
    canvas.parentElement.hidden = false;
    new Chart(canvas, {
      type: "line",
      data: { labels, datasets: [
        { label: "Фактические продажи", data: [...history.map(r => r.units), ...forecast.map(() => null)],
          borderColor: "#245db5", backgroundColor: "#245db5", spanGaps: false },
        { label: "Прогноз", data: [...history.map(() => null), ...forecast.map(r => r.units)],
          borderColor: "#267343", backgroundColor: "#267343", borderDash: [6, 4], spanGaps: false }
      ] },
      options: {
        responsive: true, maintainAspectRatio: false, animation: false,
        scales: {
          y: { beginAtZero: true, ticks: { precision: 0 }, title: { display: true, text: "Количество, шт." } },
          x: { ticks: { maxTicksLimit: 8, maxRotation: 45 } }
        }
      }
    });
    status.textContent = "Синяя линия — фактические продажи, зелёный пунктир — прогноз. Неизвестные дни показаны разрывами.";
  } catch (error) {
    // При ошибке графика серверные таблицы остаются видимыми и неизменными.
    canvas.parentElement.hidden = true;
    status.textContent = "Не удалось построить график. Используйте таблицы ниже.";
  }
})();
