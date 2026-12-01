(() => {
  const root = document.getElementById('analytics-dashboard');
  if (!root) return;

  const loadState = document.getElementById('analytics-load-state');
  const loadMessage = document.getElementById('analytics-load-message');
  const retryButton = document.getElementById('analytics-retry');
  const upcomingList = document.getElementById('upcoming-match-list');
  const upcomingState = document.getElementById('upcoming-state');
  const upcomingInsight = document.getElementById('upcoming-insight');
  const sportFilter = document.getElementById('upcoming-sport-filter');
  const organizeLink = document.getElementById('organize-sport-link');
  const charts = new Map();
  const numberFormat = new Intl.NumberFormat();
  const palette = ['#347f63', '#8ebf8d', '#d8a948', '#e17e64', '#6b8dac', '#a98ab8', '#68aaa5', '#bb826a', '#9bac56', '#8d9aaa'];
  const urls = {
    sports: root.dataset.sportsUrl,
    matches: root.dataset.matchesUrl,
    create: root.dataset.createUrl,
    bookings: root.dataset.bookingsUrl,
    myMatches: root.dataset.myMatchesUrl
  };
  const kpiFields = {
    residents: 'Residents', towers: 'Towers', flats: 'Flats', sports: 'Sports',
    matches: 'Matches', bookings: 'Bookings', feedback: 'Feedback'
  };
  let payload = null;
  let upcomingRequest = 0;

  const chartDefinitions = {
    matches_by_sport: { type: 'bar', source: 'matches_by_sport', unit: 'matches', horizontal: true, sportSelectable: true, empty: 'No match records are available yet.' },
    interests_by_sport: { type: 'bar', source: 'interests_by_sport', unit: 'resident interest records', horizontal: true, sportSelectable: true, empty: 'No sports-interest records are available yet.' },
    skill_levels: { type: 'doughnut', source: 'skill_levels', unit: 'residents', empty: 'No skill levels are recorded yet.' },
    interest_levels: { type: 'doughnut', source: 'interest_levels', unit: 'residents', empty: 'No interest levels are recorded yet.' },
    residents_by_tower: { type: 'bar', source: 'residents_by_tower', unit: 'residents', horizontal: true, empty: 'No tower records are available yet.' },
    resident_gender: { type: 'doughnut', source: 'resident_gender', unit: 'residents', empty: 'No gender values are recorded yet.' },
    registration_trend: { type: 'line', source: 'registration_trend', unit: 'resident records', empty: 'No valid registration dates are available.' },
    resident_age: { type: 'bar', source: 'resident_age', unit: 'residents', horizontal: true, empty: 'No age groups are available yet.' },
    monthly_matches: { type: 'line', source: 'monthly_matches', unit: 'matches', empty: 'No dated match records are available.' },
    match_status: { type: 'doughnut', source: 'match_status', unit: 'matches', empty: 'No match statuses are recorded yet.' },
    response_types: { type: 'bar', source: 'response_types', unit: 'response records', horizontal: true, empty: 'No match responses are recorded yet.' },
    yes_per_match: { type: 'bar', source: 'yes_per_match', unit: 'YES responses per match', horizontal: true, empty: 'There are no non-cancelled matches to compare.' },
    facility_utilization: { type: 'bar', source: 'facility_utilization', unit: 'bookings', horizontal: true, empty: 'No facilities are listed yet.' },
    booked_hours: { type: 'bar', source: 'booked_hours', unit: 'hours', horizontal: true, empty: 'No active booking hours are recorded.' },
    booking_status: { type: 'doughnut', source: 'booking_status', unit: 'booking records', empty: 'No booking rows are recorded yet.' },
    booking_share: { type: 'doughnut', source: 'booking_share', unit: '% of active bookings', empty: 'No non-cancelled bookings are available for a share.' },
    average_duration: { type: 'bar', source: 'average_duration', unit: 'hours per booking', horizontal: true, empty: 'No active booking durations are recorded.' },
    monthly_bookings: { type: 'line', source: 'monthly_bookings', unit: 'bookings', empty: 'No dated active bookings are available.' },
    average_rating: { type: 'bar', source: 'average_rating', unit: 'out of 5', horizontal: true, empty: 'No feedback ratings are recorded yet.' },
    feedback_rating_counts: { type: 'bar', source: 'feedback_rating_counts', unit: 'feedback records', horizontal: false, empty: 'No feedback rating distribution is available.' },
    feedback_experience: { type: 'doughnut', source: 'feedback_experience', unit: 'feedback records', empty: 'No feedback experience categories are recorded.' },
    feedback_residents: { type: 'doughnut', source: 'feedback_residents', unit: 'residents', empty: 'No resident records are available yet.' }
  };

  function formatNumber(value, maximumFractionDigits = 0) {
    const numeric = Number(value);
    return Number.isFinite(numeric)
      ? new Intl.NumberFormat(undefined, { maximumFractionDigits }).format(numeric)
      : '0';
  }

  function setLoading(isLoading, message, isError = false) {
    loadState.classList.toggle('is-error', isError);
    loadState.hidden = false;
    loadMessage.textContent = message;
    retryButton.hidden = isLoading || !isError;
    loadState.querySelector('.analytics-spinner').hidden = !isLoading;
    if (!isLoading && !isError) loadState.hidden = true;
  }

  function selectTab(key, updateHash = true) {
    const tab = Array.from(document.querySelectorAll('[data-analytics-tab]')).find((item) => item.dataset.analyticsTab === key);
    const panel = Array.from(document.querySelectorAll('[data-analytics-panel]')).find((item) => item.dataset.analyticsPanel === key);
    if (!tab || !panel) return;
    document.querySelectorAll('[data-analytics-tab]').forEach((item) => {
      const selected = item === tab;
      item.setAttribute('aria-selected', String(selected));
      item.tabIndex = selected ? 0 : -1;
    });
    document.querySelectorAll('[data-analytics-panel]').forEach((item) => {
      item.hidden = item !== panel;
    });
    charts.forEach((chart) => chart.resize());
    if (updateHash) history.replaceState(null, '', `#${key}`);
  }

  function topBucket(items, ignoreHidden = true) {
    const rows = (items || []).filter((item) => item && Number.isFinite(Number(item.value)) && (!ignoreHidden || item.label !== 'Small groups hidden'));
    if (!rows.length) return null;
    return rows.reduce((best, row) => Number(row.value) > Number(best.value) ? row : best);
  }

  function categoryInsight(items, noun, suppressed = false) {
    const rows = (items || []).filter((item) => item && item.label !== 'Small groups hidden');
    const highest = topBucket(rows, false);
    if (!highest || Number(highest.value) <= 0) {
      return suppressed
        ? 'Small categories were hidden for privacy, and no larger group is available to highlight.'
        : `No ${noun} are recorded in this dataset yet.`;
    }
    const tieCount = rows.filter((row) => Number(row.value) === Number(highest.value)).length;
    const lead = tieCount > 1
      ? `${tieCount} categories are tied at ${formatNumber(highest.value)} ${noun} each.`
      : `${highest.label} is highest among the categories shown, with ${formatNumber(highest.value)} ${noun}.`;
    return `${lead}${suppressed ? ' Categories with fewer than five records are hidden or grouped for privacy.' : ''}`;
  }

  function kpiInsight(key, data) {
    const field = kpiFields[key];
    const value = Number(data[field] || 0);
    switch (key) {
      case 'residents':
        return `${formatNumber(value)} resident profiles are represented in the aggregate charts.`;
      case 'towers':
        return `${formatNumber(value)} towers are listed across ${formatNumber(data.Flats || 0)} flat records.`;
      case 'flats':
        return `${formatNumber(value)} distinct flat records are in the directory; this is not a count of sports participants.`;
      case 'sports':
        return `${formatNumber(value)} sports are in the JoyQuest catalogue; recorded interests are shown in Sports Analytics.`;
      case 'matches':
        return `${formatNumber(value)} match records are retained across all dates and statuses. ${formatNumber(data.Available_Upcoming || 0)} upcoming matches currently have at least one open YES spot.`;
      case 'bookings':
        return `${formatNumber(value)} booking records are stored; ${formatNumber(data.Utilization_Bookings || 0)} non-cancelled/non-rejected records count toward utilization.`;
      case 'feedback':
        return `${formatNumber(value)} feedback records come from ${formatNumber(payload.feedback.unique_residents)} unique residents; these submissions are not a complete satisfaction survey.`;
      default:
        return `${formatNumber(value)} records are available in this category.`;
    }
  }

  function chartRows(key) {
    const definition = chartDefinitions[key];
    if (!definition) return [];
    if (key === 'yes_per_match') {
      const record = payload.yes_per_match;
      return record && record.average !== null
        ? [{ label: 'Average across non-cancelled matches', value: Number(record.average) }]
        : [];
    }
    if (key === 'average_rating') {
      const average = payload.feedback.average_rating;
      return average === null
        ? []
        : [{ label: 'Average rating', value: Number(average) }];
    }
    if (key === 'feedback_residents') {
      const total = Number(payload.kpis.Residents || 0);
      const feedbackResidents = Number(payload.feedback.unique_residents || 0);
      return [
        { label: 'Residents with feedback', value: feedbackResidents },
        { label: 'No feedback record', value: Math.max(0, total - feedbackResidents) }
      ];
    }
    return payload.charts[definition.source] || [];
  }

  function insightForChart(key, rows) {
    const suppressed = payload.suppressed_charts.includes(chartDefinitions[key]?.source);
    if (key === 'yes_per_match') {
      const average = payload.yes_per_match.average;
      if (average === null || payload.yes_per_match.match_count === 0) return 'There are no non-cancelled match records to calculate this average.';
      return `${formatNumber(average, 1)} distinct YES responses per non-cancelled match on average, across ${formatNumber(payload.yes_per_match.match_count)} matches. YES is a response, not verified attendance.`;
    }
    if (key === 'average_rating') {
      const feedback = payload.feedback;
      if (feedback.average_rating === null || feedback.rated_feedback === 0) return 'No rated feedback records are available for an average.';
      return `The mean is ${formatNumber(feedback.average_rating, 2)} out of 5 across ${formatNumber(feedback.rated_feedback)} rated feedback records.`;
    }
    if (key === 'feedback_residents') {
      const feedbackResidents = Number(payload.feedback.unique_residents || 0);
      const totalResidents = Number(payload.kpis.Residents || 0);
      if (!totalResidents) return 'There are no resident records to compare yet.';
      const coverage = feedbackResidents / totalResidents * 100;
      return `${formatNumber(feedbackResidents)} of ${formatNumber(totalResidents)} residents (${formatNumber(coverage, 1)}%) have at least one feedback record. This is submission coverage, not a satisfaction measure.`;
    }
    if (key === 'booked_hours') {
      const totalHours = rows.reduce((sum, item) => sum + Math.max(0, Number(item.value) || 0), 0);
      if (totalHours === 0) return 'No non-cancelled/non-rejected booking duration is recorded, so no facility hours are counted.';
      return categoryInsight(rows, 'booked hours') + ` ${formatNumber(totalHours, 1)} booked hours are counted in total.`;
    }
    if (key === 'average_duration') {
      const rowsWithDuration = rows.filter((item) => Number(item.value) > 0);
      if (!rowsWithDuration.length) return 'No positive duration values are recorded for non-cancelled/non-rejected bookings.';
      return categoryInsight(rowsWithDuration, 'hours per booking');
    }
    if (key === 'booking_share') {
      const nonzero = rows.filter((item) => Number(item.value) > 0);
      return nonzero.length ? categoryInsight(nonzero, '% of non-cancelled bookings') : 'No non-cancelled/non-rejected bookings are available to calculate facility share.';
    }
    if (key === 'facility_utilization') {
      const booked = rows.reduce((sum, item) => sum + Number(item.value || 0), 0);
      return booked ? categoryInsight(rows, 'non-cancelled bookings') + ` ${formatNumber(booked)} such bookings are counted across listed facilities.` : 'No non-cancelled/non-rejected booking is linked to a listed facility.';
    }
    if (key === 'registration_trend') return categoryInsight(rows, 'resident registrations');
    if (key === 'monthly_matches') return categoryInsight(rows, 'matches');
    if (key === 'monthly_bookings') return categoryInsight(rows, 'non-cancelled bookings');
    if (key === 'matches_by_sport') return categoryInsight(rows, 'match records');
    if (key === 'interests_by_sport') return categoryInsight(rows, 'resident interest records', suppressed);
    if (key === 'residents_by_tower') return categoryInsight(rows, 'resident profiles', suppressed);
    if (key === 'resident_gender' || key === 'resident_age' || key === 'skill_levels' || key === 'interest_levels') {
      const noun = key === 'skill_levels' || key === 'interest_levels' ? 'residents' : 'resident profiles';
      return categoryInsight(rows, noun, suppressed);
    }
    if (key === 'feedback_rating_counts') return categoryInsight(rows, 'feedback records', suppressed);
    if (key === 'feedback_experience') return categoryInsight(rows, 'feedback records', suppressed);
    if (key === 'match_status') return categoryInsight(rows, 'match records');
    if (key === 'booking_status') return categoryInsight(rows, 'booking records');
    if (key === 'response_types') return categoryInsight(rows, 'response records');
    return categoryInsight(rows, chartDefinitions[key]?.unit || 'records', suppressed);
  }

  function setChartInsight(key, message) {
    const container = document.querySelector(`[data-chart-insight="${key}"]`);
    if (container) container.querySelector('span').textContent = message;
  }

  function selectSport(sport) {
    if (!sport) return;
    sportFilter.value = sport;
    const matchesUrl = new URL(urls.matches, window.location.origin);
    matchesUrl.searchParams.set('sport', sport);
    document.querySelectorAll('[data-selected-sport-action]').forEach((link) => {
      link.href = matchesUrl.toString();
      link.textContent = `Find ${sport} matches ↗`;
    });
    const createUrl = new URL(urls.create, window.location.origin);
    createUrl.searchParams.set('sport', sport);
    organizeLink.href = createUrl.toString();
    loadUpcoming(sport);
  }

  function resetSportLinks() {
    document.querySelectorAll('[data-selected-sport-action]').forEach((link) => {
      link.href = urls.matches;
      link.textContent = 'Find matches by sport ↗';
    });
  }

  function configureSportControls() {
    const sports = (payload.charts.matches_by_sport || []).map((item) => item.label).filter((label) => label && label !== 'Small groups hidden');
    const existing = new Set(Array.from(sportFilter.options).map((option) => option.value));
    sports.forEach((sport) => {
      if (existing.has(sport)) return;
      const option = document.createElement('option');
      option.value = sport;
      option.textContent = sport;
      sportFilter.appendChild(option);
    });
  }

  function formatDate(dateText) {
    if (!dateText) return 'Date not recorded';
    const [year, month, day] = dateText.split('-').map(Number);
    if (!year || !month || !day) return dateText;
    return new Intl.DateTimeFormat(undefined, { day: 'numeric', month: 'short', year: 'numeric' }).format(new Date(year, month - 1, day));
  }

  function formatClock(timeText) {
    if (!timeText) return 'Time not recorded';
    const [hourText, minuteText] = timeText.split(':');
    const hour = Number(hourText);
    if (!Number.isFinite(hour)) return timeText;
    const suffix = hour >= 12 ? 'PM' : 'AM';
    const displayHour = hour % 12 || 12;
    return `${displayHour}:${minuteText || '00'} ${suffix}`;
  }

  function renderUpcoming(matches, sport = '', totalCount = null) {
    upcomingList.replaceChildren();
    const noun = sport ? `${sport} matches` : 'upcoming matches';
    if (!matches.length) {
      upcomingState.classList.remove('is-error');
      upcomingState.textContent = sport
        ? `No upcoming ${sport} matches with an open spot are recorded right now.`
        : 'No upcoming matches with an open spot are recorded right now.';
      upcomingInsight.textContent = sport
        ? `No joinable upcoming ${sport} matches were returned by the live match query.`
        : 'No upcoming match with a remaining YES spot was found in the live data.';
      return;
    }
    upcomingState.classList.remove('is-error');
    const limitText = matches.length === 8 ? 'Showing the first 8 results.' : `${formatNumber(matches.length)} ${noun} found.`;
    upcomingState.textContent = totalCount !== null
      ? `${formatNumber(matches.length)} shown${totalCount > matches.length ? ` of ${formatNumber(totalCount)} joinable upcoming matches` : ''}.`
      : limitText;
    upcomingInsight.textContent = totalCount !== null
      ? `${formatNumber(totalCount)} upcoming matches have at least one open YES spot across the community.`
      : `${matches.length === 8 ? 'At least ' : ''}${formatNumber(matches.length)} joinable upcoming ${sport ? sport + ' ' : ''}matches were found.`;

    matches.forEach((match) => {
      const article = document.createElement('article');
      article.className = 'analytics-match-card';
      const header = document.createElement('div');
      header.className = 'analytics-match-card-head';
      const tag = document.createElement('span');
      tag.className = 'sport-tag';
      tag.textContent = match.sport || 'JoyQuest sport';
      const spots = document.createElement('span');
      spots.className = 'status-badge status-open';
      spots.textContent = `${formatNumber(match.spots_left)} open ${match.spots_left === 1 ? 'spot' : 'spots'}`;
      header.append(tag, spots);
      const title = document.createElement('h4');
      title.textContent = `${match.sport || 'Community'} game`;
      const when = document.createElement('p');
      when.textContent = `${formatDate(match.match_date)} · ${formatClock(match.start_time)}`;
      const place = document.createElement('p');
      place.textContent = `${match.facility || 'Facility to be confirmed'}${match.tower_name ? ` · ${match.tower_name}` : ''}`;
      const lineup = document.createElement('p');
      lineup.textContent = `${formatNumber(match.players_joined)} of ${formatNumber(match.players_required)} YES spots filled`;
      const action = document.createElement('a');
      action.className = 'button button-light button-full';
      action.href = match.match_url;
      action.textContent = 'Join match / view details ↗';
      article.append(header, title, when, place, lineup, action);
      upcomingList.appendChild(article);
    });
  }

  async function loadUpcoming(sport = '') {
    const requestId = ++upcomingRequest;
    upcomingState.classList.remove('is-error');
    upcomingState.textContent = 'Checking current matches…';
    upcomingInsight.textContent = 'Loading actual upcoming matches…';
    upcomingList.replaceChildren();
    try {
      const endpoint = new URL(root.dataset.upcomingUrl, window.location.origin);
      if (sport) endpoint.searchParams.set('sport', sport);
      const response = await fetch(endpoint, { headers: { Accept: 'application/json' } });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || 'Upcoming matches could not be loaded.');
      if (requestId !== upcomingRequest) return;
      renderUpcoming(result.matches || [], sport);
    } catch (error) {
      if (requestId !== upcomingRequest) return;
      upcomingState.classList.add('is-error');
      upcomingState.textContent = error.message || 'Upcoming matches could not be loaded. Try again later.';
      upcomingInsight.textContent = 'A data-driven match insight is unavailable until the live match query succeeds.';
    }
  }

  function createChart(key, rows) {
    const definition = chartDefinitions[key];
    const card = document.querySelector(`[data-chart-card="${key}"]`);
    if (!definition || !card) return;
    const wrap = card.querySelector('.analytics-chart-wrap');
    const canvas = card.querySelector('canvas');
    const loading = card.querySelector('.analytics-chart-loading');
    setChartInsight(key, insightForChart(key, rows));
    if (!window.Chart) {
      loading.textContent = 'Chart.js did not load. The aggregate insight is still available above.';
      return;
    }
    if (!rows.length) {
      loading.textContent = definition.empty;
      return;
    }
    const labels = rows.map((item) => item.label);
    const values = rows.map((item) => item.value === null ? null : Number(item.value));
    if (definition.horizontal) {
      wrap.style.height = `${Math.max(240, Math.min(500, 115 + rows.length * 24))}px`;
    }
    const paletteForRows = rows.map((_item, index) => palette[index % palette.length]);
    const options = {
      responsive: true,
      maintainAspectRatio: false,
      interaction: { intersect: true, mode: 'nearest' },
      plugins: {
        legend: {
          display: definition.type === 'doughnut',
          position: 'bottom',
          labels: { color: '#5e6d7a', boxWidth: 10, boxHeight: 10, padding: 12, font: { size: 9 } }
        },
        tooltip: {
          callbacks: {
            label(context) {
              const value = context.parsed?.x ?? context.parsed?.y ?? context.raw;
              const unit = definition.unit;
              return `${context.label}: ${formatNumber(value, unit.includes('hours') || unit.includes('out of') || unit.includes('%') ? 2 : 0)} ${unit}`;
            }
          }
        }
      },
      onClick(_event, elements) {
        if (!definition.sportSelectable || !elements.length) return;
        const item = rows[elements[0].index];
        if (item && item.label !== 'Small groups hidden') selectSport(item.label);
      }
    };
    if (definition.type !== 'doughnut') {
      if (definition.horizontal) options.indexAxis = 'y';
      options.scales = {
        x: { beginAtZero: true, ticks: { color: '#75828d', precision: 0, font: { size: 9 } }, grid: { color: '#edf1ef' } },
        y: { beginAtZero: !definition.horizontal, ticks: { color: '#586978', autoSkip: true, maxTicksLimit: 12, font: { size: 9 } }, grid: { color: definition.horizontal ? '#edf1ef' : 'transparent' } }
      };
      if (key === 'booking_share') {
        options.indexAxis = 'x';
        options.scales.y.max = 100;
        options.scales.y.ticks.callback = (value) => `${value}%`;
      }
      if (key === 'average_rating') {
        options.indexAxis = 'y';
        options.scales.x.max = 5;
        options.scales.x.ticks.callback = (value) => `${value}/5`;
      }
    }
    const dataSet = {
      label: definition.unit,
      data: values,
      borderWidth: definition.type === 'line' ? 2 : 1,
      borderColor: definition.type === 'line' ? '#347f63' : '#fff',
      backgroundColor: definition.type === 'line' ? 'rgba(52,127,99,.12)' : paletteForRows,
      pointBackgroundColor: '#347f63',
      pointRadius: definition.type === 'line' ? 3 : 0,
      fill: definition.type === 'line',
      tension: .28,
      borderRadius: definition.type === 'bar' ? 6 : 0
    };
    const chart = new window.Chart(canvas, { type: definition.type, data: { labels, datasets: [dataSet] }, options });
    charts.set(key, chart);
    wrap.classList.add('is-loaded');
  }

  function showPayload(data) {
    payload = data;
    document.querySelectorAll('[data-kpi-value]').forEach((element) => {
      const key = element.dataset.kpiValue;
      element.textContent = formatNumber(data.kpis[kpiFields[key]]);
    });
    document.querySelectorAll('[data-kpi-insight]').forEach((element) => {
      const key = element.dataset.kpiInsight;
      element.querySelector('span').textContent = kpiInsight(key, data.kpis);
    });
    Object.keys(chartDefinitions).forEach((key) => createChart(key, chartRows(key)));
    configureSportControls();
    renderUpcoming(data.upcoming_matches || [], '', Number(data.kpis.Available_Upcoming || 0));
  }

  async function loadDashboard() {
    setLoading(true, 'Loading live community data…');
    try {
      const response = await fetch(root.dataset.apiUrl, { headers: { Accept: 'application/json' } });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || 'Analytics are temporarily unavailable.');
      showPayload(result);
      setLoading(false, 'Loaded');
    } catch (error) {
      setLoading(false, error.message || 'Analytics could not be loaded. Please try again.', true);
      document.querySelectorAll('[data-chart-insight] span').forEach((node) => {
        node.textContent = 'A data-driven insight is unavailable until the aggregate query succeeds.';
      });
    }
  }

  document.querySelectorAll('[data-analytics-tab]').forEach((tab, index, tabs) => {
    tab.addEventListener('click', () => selectTab(tab.dataset.analyticsTab));
    tab.addEventListener('keydown', (event) => {
      if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
      event.preventDefault();
      let next = index;
      if (event.key === 'ArrowRight') next = (index + 1) % tabs.length;
      if (event.key === 'ArrowLeft') next = (index - 1 + tabs.length) % tabs.length;
      if (event.key === 'Home') next = 0;
      if (event.key === 'End') next = tabs.length - 1;
      tabs[next].focus();
      selectTab(tabs[next].dataset.analyticsTab);
    });
  });
  document.querySelectorAll('[data-open-analytics-tab]').forEach((link) => {
    link.addEventListener('click', (event) => {
      const key = link.dataset.openAnalyticsTab;
      if (!document.querySelector(`[data-analytics-panel="${key}"]`)) return;
      event.preventDefault();
      selectTab(key);
      document.querySelector(`[data-analytics-tab="${key}"]`).focus();
    });
  });
  sportFilter.addEventListener('change', () => {
    const sport = sportFilter.value;
    if (sport) {
      const createUrl = new URL(urls.create, window.location.origin);
      createUrl.searchParams.set('sport', sport);
      organizeLink.href = createUrl.toString();
      loadUpcoming(sport);
    } else {
      organizeLink.href = urls.create;
      resetSportLinks();
      renderUpcoming(payload?.upcoming_matches || [], '', Number(payload?.kpis?.Available_Upcoming || 0));
    }
  });
  retryButton.addEventListener('click', loadDashboard);

  const initialTab = window.location.hash.replace('#', '');
  const validInitialTab = Array.from(document.querySelectorAll('[data-analytics-tab]')).some((item) => item.dataset.analyticsTab === initialTab);
  selectTab(validInitialTab ? initialTab : 'overview', false);
  loadDashboard();
})();
