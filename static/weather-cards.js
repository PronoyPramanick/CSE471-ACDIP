(() => {
  const cards = [...document.querySelectorAll('.alert-card')];
  const observer = 'IntersectionObserver' in window
    ? new IntersectionObserver(entries => entries.forEach(entry => {
        if (entry.isIntersecting) {
          observer.unobserve(entry.target);
          loadWeather(entry.target);
        }
      }), { rootMargin: '120px' })
    : null;

  function addText(parent, tag, text, className) {
    const element = document.createElement(tag);
    element.textContent = text;
    if (className) element.className = className;
    parent.append(element);
    return element;
  }

  async function loadWeather(widget) {
    const message = widget.querySelector('.inline-weather-message');
    const location = widget.dataset.location;
    try {
      const url = new URL('/api/weather/location', window.location.origin);
      url.searchParams.set('location', location);
      const response = await fetch(url, {headers: {'Accept': 'application/json'}});
      const weather = await response.json();
      if (!response.ok || weather.error) throw new Error(weather.error || 'Weather unavailable.');

      message.textContent = `${weather.current.description}, ${weather.current.temperature ?? '—'} °C · Wind ${weather.current.wind_kmh} km/h`;
      if (weather.days?.length) {
        const today = weather.days[0];
        addText(widget, 'small', `Today: ${today.min_temp ?? '—'}–${today.max_temp ?? '—'} °C · Rain chance ${today.rain_chance}%`);
      }
      addText(widget, 'small', `OpenWeather · Updated ${weather.updated_at}`);
    } catch (error) {
      message.textContent = error.message === 'Weather unavailable.'
        ? error.message
        : 'Weather is unavailable for this district right now.';
      widget.classList.add('inline-weather-error');
    }
  }

  cards.forEach(card => {
    const location = card.querySelector('.alert-location-tag')?.textContent?.trim();
    const insertionPoint = card.querySelector('.alert-copy time');
    if (!location || !insertionPoint) return;

    const widget = document.createElement('div');
    widget.className = 'inline-weather';
    widget.dataset.location = location;
    widget.setAttribute('role', 'status');
    addText(widget, 'strong', 'Local weather');
    addText(widget, 'span', 'Loading OpenWeather data…', 'inline-weather-message');
    insertionPoint.after(widget);
    if (observer) observer.observe(widget);
    else loadWeather(widget);
  });
})();
