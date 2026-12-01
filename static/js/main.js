document.addEventListener('DOMContentLoaded', () => {
  const menuButton = document.querySelector('.menu-toggle');
  const navigation = document.querySelector('.primary-nav');
  if (menuButton && navigation) {
    menuButton.addEventListener('click', () => {
      const isOpen = navigation.classList.toggle('nav-open');
      menuButton.setAttribute('aria-expanded', String(isOpen));
      menuButton.setAttribute('aria-label', isOpen ? 'Close navigation' : 'Open navigation');
    });
  }

  document.querySelectorAll('.flash-close').forEach((button) => {
    button.addEventListener('click', () => button.closest('.flash')?.remove());
  });

  document.querySelectorAll('form[data-confirm]').forEach((form) => {
    form.addEventListener('submit', (event) => {
      if (!window.confirm(form.dataset.confirm || 'Continue with this action?')) {
        event.preventDefault();
      }
    });
  });

  const residentId = document.querySelector('#resident_id');
  const residentStatus = document.querySelector('#resident-check');
  if (residentId && residentStatus) {
    let timer;
    residentId.addEventListener('input', () => {
      window.clearTimeout(timer);
      const value = residentId.value.trim().toUpperCase();
      residentStatus.className = 'field-hint';
      if (value.length < 2) {
        residentStatus.textContent = 'Your ID is checked against the JoyQuest resident list.';
        return;
      }
      residentStatus.textContent = 'Checking Resident ID…';
      timer = window.setTimeout(async () => {
        try {
          const response = await fetch(`/api/residents/${encodeURIComponent(value)}/availability`, {
            headers: { Accept: 'application/json' },
          });
          const result = await response.json();
          residentStatus.textContent = result.message;
          residentStatus.classList.add(result.exists && !result.registered ? 'field-ok' : 'field-error');
        } catch (_error) {
          residentStatus.textContent = 'We could not check right now. You can still submit your ID.';
        }
      }, 350);
    });
  }

  const availabilityPanel = document.querySelector('#facility-availability');
  const bookingForm = document.querySelector('.booking-form');
  const facilitySelect = document.querySelector('#booking-facility');
  const availabilityFeedback = document.querySelector('#availability-feedback');
  const availabilityList = document.querySelector('#availability-list');
  if (availabilityPanel && bookingForm && facilitySelect && availabilityFeedback && availabilityList) {
    const sportInput = document.querySelector('#booking-sport');
    const dateInput = document.querySelector('#booking-date');
    const startInput = document.querySelector('#booking-start-time');
    const durationInput = document.querySelector('#booking-duration');
    const facilityOptions = Array.from(facilitySelect.options).slice(1).map((option) => ({
      option,
      name: option.value,
    }));
    const resetFacilityChoices = () => {
      facilityOptions.forEach(({ option, name }) => {
        option.disabled = true;
        option.textContent = `${name} — check availability`;
      });
      facilitySelect.value = '';
    };
    const formatTime = (value) => {
      const [hours, minutes] = value.split(':').map(Number);
      const suffix = hours >= 12 ? 'PM' : 'AM';
      const displayHour = hours % 12 || 12;
      return `${displayHour}:${String(minutes).padStart(2, '0')} ${suffix}`;
    };
    const formatDate = (value) => {
      const [year, month, day] = value.split('-').map(Number);
      return new Date(year, month - 1, day).toLocaleDateString(undefined, {
        day: 'numeric', month: 'short', year: 'numeric',
      });
    };
    const formatConflict = (conflict) => {
      if (!conflict) return 'time conflict';
      const startDate = formatDate(conflict.start_date);
      const endDate = formatDate(conflict.end_date);
      const interval = `${formatTime(conflict.start_time)}–${formatTime(conflict.end_time)}`;
      return conflict.start_date === conflict.end_date
        ? `${interval} on ${startDate}`
        : `${startDate}, ${formatTime(conflict.start_time)} – ${endDate}, ${formatTime(conflict.end_time)}`;
    };
    const makeAvailabilityCard = (facility) => {
      const card = document.createElement('article');
      card.className = `availability-card ${facility.available ? 'is-available' : 'is-unavailable'}`;

      const copy = document.createElement('div');
      copy.className = 'availability-card-copy';
      const name = document.createElement('h3');
      name.textContent = facility.name;
      copy.append(name);
      const details = document.createElement('p');
      details.textContent = [facility.type, facility.capacity ? `Capacity ${facility.capacity}` : '']
        .filter(Boolean).join(' · ');
      copy.append(details);
      if (!facility.available && facility.conflict) {
        const conflict = document.createElement('small');
        conflict.textContent = `Booked ${formatConflict(facility.conflict)}`;
        copy.append(conflict);
      }

      const action = document.createElement('div');
      action.className = 'availability-card-action';
      const status = document.createElement('span');
      status.className = `availability-status ${facility.available ? 'status-available' : 'status-unavailable'}`;
      status.textContent = facility.available ? 'Available' : 'Not available';
      action.append(status);
      if (facility.available) {
        const selectButton = document.createElement('button');
        selectButton.className = 'button button-small button-outline';
        selectButton.type = 'button';
        selectButton.textContent = 'Select';
        selectButton.addEventListener('click', () => {
          facilitySelect.value = facility.name;
          facilitySelect.dispatchEvent(new Event('change', { bubbles: true }));
          facilitySelect.focus();
        });
        action.append(selectButton);
      }
      card.append(copy, action);
      return card;
    };

    let debounceTimer;
    let activeController;
    let latestRequest = 0;
    let verifiedKey = '';
    let availableFacilities = new Set();
    const currentKey = () => [sportInput.value, dateInput.value, startInput.value, durationInput.value].join('|');
    const showError = (message) => {
      availabilityFeedback.className = 'availability-feedback availability-error';
      availabilityFeedback.textContent = message;
      availabilityList.replaceChildren();
    };
    const refreshAvailability = async () => {
      window.clearTimeout(debounceTimer);
      activeController?.abort();
      const requestNumber = ++latestRequest;
      verifiedKey = '';
      availableFacilities = new Set();
      resetFacilityChoices();
      availabilityList.replaceChildren();
      const sport = sportInput.value.trim();
      const bookingDate = dateInput.value;
      const startTime = startInput.value;
      const duration = durationInput.value;
      if (!sport || !bookingDate || !startTime || !duration) {
        availabilityFeedback.className = 'availability-feedback';
        availabilityFeedback.textContent = 'Choose a sport, date, start time and duration to check every facility.';
        return;
      }

      availabilityFeedback.className = 'availability-feedback is-loading';
      availabilityFeedback.textContent = 'Checking the facility schedule…';
      debounceTimer = window.setTimeout(async () => {
        const controller = new AbortController();
        activeController = controller;
        const query = new URLSearchParams({
          sport, booking_date: bookingDate, start_time: startTime, duration,
        });
        try {
          const response = await fetch(`${availabilityPanel.dataset.endpoint}?${query}`, {
            headers: { Accept: 'application/json' },
            signal: controller.signal,
          });
          let result;
          try {
            result = await response.json();
          } catch (_parseError) {
            throw new Error('Availability is unavailable right now. Refresh the page or try again shortly.');
          }
          if (requestNumber !== latestRequest) return;
          if (!response.ok) throw new Error(result.error || 'Availability could not be checked.');

          const statuses = new Map((result.facilities || []).map((facility) => [facility.name, facility]));
          facilityOptions.forEach(({ option, name }) => {
            const facility = statuses.get(name);
            option.disabled = !facility?.available;
            option.textContent = facility
              ? `${name} — ${facility.available ? 'Available' : `Not available · ${formatConflict(facility.conflict)}`}`
              : `${name} — unavailable`;
            if (facility?.available) availableFacilities.add(name);
          });
          availabilityList.replaceChildren(...(result.facilities || []).map(makeAvailabilityCard));
          if (!result.facilities?.length) {
            availabilityList.textContent = 'No facilities are listed in JoyQuest.';
          }
          verifiedKey = currentKey();
          availabilityFeedback.className = 'availability-feedback';
          availabilityFeedback.textContent = result.facilities?.length
            ? 'Select an available facility below or in the booking form.'
            : 'There are no facilities to book right now.';
        } catch (error) {
          if (error.name === 'AbortError' || requestNumber !== latestRequest) return;
          showError(error.message || 'We could not check availability. Please try again.');
        }
      }, 250);
    };

    [sportInput, dateInput, startInput, durationInput].forEach((input) => {
      input.addEventListener('input', refreshAvailability);
      input.addEventListener('change', refreshAvailability);
    });
    bookingForm.addEventListener('submit', (event) => {
      if (verifiedKey !== currentKey() || !availableFacilities.has(facilitySelect.value)) {
        event.preventDefault();
        availabilityFeedback.className = 'availability-feedback availability-error';
        availabilityFeedback.textContent = 'Check availability and choose an available facility before booking.';
        availabilityPanel.scrollIntoView({ behavior: 'smooth', block: 'center' });
      }
    });
    resetFacilityChoices();
  }

  const dateInputs = document.querySelectorAll('input[type="date"]');
  const today = new Date();
  const localToday = new Date(today.getTime() - today.getTimezoneOffset() * 60000).toISOString().slice(0, 10);
  dateInputs.forEach((input) => {
    if (!input.hasAttribute('min')) input.min = localToday;
  });
});
