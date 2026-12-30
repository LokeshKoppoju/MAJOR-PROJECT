'use strict';

(() => {
  // The customer app owns authentication, CSRF, and navigation.
  const make = (tag, content) => {
    const item = document.createElement(tag);
    if (content !== undefined) item.textContent = content;
    return item;
  };
  const labels = {FEEDBACK: 'Feedback', COMPLAINT: 'Complaint', RATING: 'Parking rating'};
  const statuses = {OPEN: 'Submitted', IN_PROGRESS: 'In progress', RESOLVED: 'Resolved'};
  function field(form, title, node) {
    const label = make('label', title);
    label.htmlFor = node.id;
    form.append(label, node);
  }
  function option(value, label) {
    const node = make('option', label);
    node.value = value;
    return node;
  }
  let built = false, list, notice, kind, booking, score, subject, details, send;
  let listRequest = 0, bookingRequest = 0;
  const say = (message, error = false) => {
    notice.textContent = message;
    notice.className = error ? 'error' : 'muted';
  };

  function setup() {
    const host = document.getElementById('support');
    const heading = make('h2', 'Help & feedback');
    const help = make('details');
    help.append(make('summary', 'Parking help'),
      make('p', 'Open My bookings to find a reservation reference, payment status or access pass.'),
      make('p', 'At a gate, show your access pass to the parking attendant. Never include passwords, QR tokens, or card details in a support message.'),
      make('p', 'Use a complaint for issues that need review. Leave a rating after completing a parking session.'));
    const form = make('form');
    kind = make('select');
    kind.id = 'supportKind';
    for (const [value, name] of Object.entries(labels)) kind.append(option(value, name));
    field(form, 'Type', kind);
    const category=make('select');category.id='supportCategory';
    for(const name of ['General feedback','Booking issue','Payment issue','QR code or entry issue','Parking availability','Incorrect facility information','Account issue','Application bug','Feature request'])category.append(option(name,name));
    field(form,'Category',category);
    subject = make('input');
    subject.id = 'supportSubject';
    subject.required = true;
    subject.minLength = 3;
    subject.maxLength = 120;
    field(form, 'Subject', subject);
    details = make('textarea');
    details.id = 'supportDetails';
    details.required = true;
    details.minLength = 10;
    details.maxLength = 1900;
    details.rows = 4;
    field(form, 'Details', details);
    booking = make('select');
    booking.id = 'supportBooking';
    booking.append(option('', 'No booking linked'));
    field(form, 'Reservation', booking);
    const scoreArea = make('div');
    scoreArea.hidden = true;
    score = make('select');
    score.id = 'supportScore';
    score.append(option('', 'Choose 1 to 5'));
    for (let i = 1; i <= 5; i++) score.append(option(String(i), i + ' out of 5'));
    field(scoreArea, 'Rating', score);
    send = make('button', 'Submit');
    send.type = 'submit';
    form.append(scoreArea, send);
    notice = make('p');
    notice.setAttribute('role', 'status');
    notice.setAttribute('aria-live', 'polite');
    list = make('div');
    host.append(heading, help, form, notice, make('h3', 'Your submissions'), list);
    kind.onchange = () => {
      scoreArea.hidden = kind.value !== 'RATING';
      score.required = kind.value === 'RATING';
      booking.required = score.required;
      loadBookingsForSupport();
    };
    form.onsubmit = async event => {
      event.preventDefault();
      send.disabled = true;
      try {
        const body = {kind: kind.value, subject: subject.value, message: '['+category.value+'] '+details.value};
        if (booking.value) body.reservation_id = booking.value;
        if (kind.value === 'RATING') body.rating = Number(score.value);
        const saved = await api('/api/support/cases', 'POST', body);
        subject.value = '';
        details.value = '';
        score.value = '';
        say('Saved. Reference ' + saved.case_id.slice(0, 8) + '.');
        await loadCases(0);
      } catch (error) {
        say(error.message, true);
      } finally {
        send.disabled = false;
      }
    };
    built = true;
  }

  async function loadBookingsForSupport() {
    const request = ++bookingRequest;
    const selected = booking.value;
    const ratingsOnly = kind.value === 'RATING';
    const placeholder = ratingsOnly ? 'Select a completed booking' : 'No booking linked';
    booking.replaceChildren(option('', placeholder));
    try {
      const result = await api('/api/bookings');
      if (request !== bookingRequest) return;
      for (const b of result.reservations || []) {
        if (ratingsOnly && b.status !== 'COMPLETED') continue;
        const label = [b.reservation_code || b.reservation_id, b.parking_id, b.status].filter(Boolean).join(' · ');
        booking.append(option(b.reservation_id, label));
      }
      if (Array.from(booking.options).some(item => item.value === selected)) booking.value = selected;
      if (result.partial_failure_facilities?.length) booking.options[0].textContent = placeholder + ' (some facilities unavailable)';
      else if (ratingsOnly && booking.options.length === 1) booking.options[0].textContent = 'No completed bookings available';
    } catch (_) {
      if (request === bookingRequest) booking.options[0].textContent = placeholder + ' (bookings unavailable)';
    }
  }

  async function loadCases(offset) {
    const request = ++listRequest;
    try {
      const result = await api('/api/support/cases?offset=' + offset);
      if (request !== listRequest) return;
      const cards = result.cases.map(item => {
        const card = make('article');
        card.className = 'facility-card';
        const summary = labels[item.kind] + ' · ' + (item.kind === 'RATING' ? item.rating + '/5' : statuses[item.status])
          + ' · ' + new Date(item.created_at * 1000).toLocaleDateString();
        card.append(make('small','Reference '+item.case_id.slice(0,8)),make('h4', item.subject), make('p', summary), make('p', item.message));
        if (item.customer_reply) card.append(make('p', 'ParkFlow reply: ' + item.customer_reply));
        return card;
      });
      if (!cards.length) cards.push(make('p', 'No submissions yet.'));
      if (offset > 0) {
        const back = make('button', 'Newer submissions');
        back.onclick = () => loadCases(Math.max(0, offset - 30));
        cards.push(back);
      }
      if (result.next_offset !== null) {
        const next = make('button', 'Older submissions');
        next.onclick = () => loadCases(result.next_offset);
        cards.push(next);
      }
      list.replaceChildren(...cards);
    } catch (error) {
      if (request === listRequest) list.replaceChildren(make('p', 'Could not load submissions: ' + error.message));
    }
  }
  window.parkflowLoadSupport = () => {
    if (!built) setup();
    loadCases(0);
    loadBookingsForSupport();
  };
})();
