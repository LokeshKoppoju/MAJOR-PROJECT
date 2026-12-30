'use strict';

(() => {
  const el = (name, value) => {
    const node = document.createElement(name);
    if (value !== undefined) node.textContent = value;
    return node;
  };
  function field(form, caption, key, attrs) {
    const label = el('label', caption);
    label.htmlFor = key;
    const input = el('input');
    input.id = key;
    for (const [attribute, value] of Object.entries(attrs)) input.setAttribute(attribute, value);
    form.append(label, input);
    return input;
  }
  function button(caption, type='button') {
    const node = el('button', caption);
    node.type = type;
    return node;
  }
  const status = () => {
    const node = el('p');
    node.setAttribute('role', 'status');
    node.setAttribute('aria-live', 'polite');
    return node;
  };
  function report(node, value, error=false) {
    node.textContent = value;
    node.className = error ? 'error' : 'muted';
  }

  function mountReset() {
    const host = document.getElementById('accountRecoveryPublic');
    if (!host) return;
    const panel = el('details');
    panel.append(el('summary', 'Forgot your password?'),
      el('p', 'Use the offline recovery code you saved earlier. ParkFlow does not email or text reset codes.'));
    const form = el('form');
    const email = field(form, 'Account email', 'recoverEmail', {
      type:'email', autocomplete:'username', required:'', maxlength:'254'
    });
    const code = field(form, 'Recovery code', 'recoverCode', {
      type:'password', autocomplete:'off', spellcheck:'false', required:'', maxlength:'60'
    });
    const password = field(form, 'New password (at least 12 characters)', 'recoverPassword', {
      type:'password', autocomplete:'new-password', required:'', minlength:'12', maxlength:'256'
    });
    const submit = button('Reset password', 'submit');
    const result = status();
    form.append(submit, result);
    form.onsubmit = async event => {
      event.preventDefault();
      submit.disabled = true;
      try {
        const response = await fetch('/api/account/recovery/reset', {
          method:'POST', credentials:'same-origin', cache:'no-store',
          headers:{'Content-Type':'application/json'},
          body:JSON.stringify({email:email.value, recovery_code:code.value, new_password:password.value})
        });
        const updated = await response.json();
        if (!response.ok) throw Error(typeof updated.detail === 'string' ? updated.detail : 'Password reset failed');
        const signInEmail = document.getElementById('email');
        if (signInEmail) signInEmail.value = email.value;
        const signInPassword = document.getElementById('password');
        if (signInPassword) signInPassword.value = '';
        sessionStorage.removeItem('parkflow_csrf');
        form.reset();
        report(result, 'Password reset. Sign in with the new password, then generate another recovery code.');
      } catch (error) {
        password.value = '';
        report(result, error.message, true);
      } finally {
        submit.disabled = false;
      }
    };
    panel.append(form);
    host.append(panel);
  }

  let settings, reloadGeneration = 0;
  function mountSettings(host) {
    host.replaceChildren();
    const profile = el('form');
    const name = field(profile, 'Name (optional)', 'accountDisplayName', {
      autocomplete:'name', maxlength:'120'
    });
    const phone = field(profile, 'Phone (optional, international format)', 'accountPhone', {
      type:'tel', autocomplete:'tel', maxlength:'32', placeholder:'+919876543210'
    });
    const profileSave = button('Save account details','submit');
    const profileStatus = status();
    profile.append(profileSave, profileStatus);
    profile.onsubmit = async event => {
      event.preventDefault();
      profileSave.disabled = true;
      try {
        const result = await api('/api/account/settings','PATCH',{name:name.value, phone:phone.value});
        name.value = result.name || '';
        phone.value = result.phone || '';
        report(profileStatus,'Account details saved.');
      } catch (error) {
        report(profileStatus,error.message,true);
      } finally {
        profileSave.disabled = false;
      }
    };

    const codeForm = el('form');
    const password = field(codeForm, 'Current password', 'recoveryCurrentPassword', {
      type:'password', autocomplete:'current-password', required:'', minlength:'10', maxlength:'256'
    });
    const generate = button('Generate one-use recovery code','submit');
    const revoke = button('Revoke recovery code');
    revoke.className = 'secondary';
    const codeStatus = status();
    const recoveryState = el('p');
    recoveryState.className = 'muted';
    const codeArea = el('div');
    codeArea.hidden = true;
    const code = el('code');
    const hide = button('Hide code');
    let credentialEpoch = 0;
    const clearCode = () => {
      code.textContent = '';
      codeArea.hidden = true;
    };
    hide.onclick = clearCode;
    codeArea.append(el('p','Save this code privately. It is shown once and cannot be retrieved.'),code,hide);

    async function manageCode(method) {
      const operationEpoch = credentialEpoch;
      generate.disabled = true;
      revoke.disabled = true;
      clearCode();
      try {
        const data = await api('/api/account/recovery/code',method,{current_password:password.value});
        if (operationEpoch !== credentialEpoch) return;
        if (method === 'POST') {
          if (host.closest('.view')?.classList.contains('hidden')) {
            report(codeStatus,'The code was generated while this panel was closed. Generate another to view it.');
          } else {
            code.textContent = data.recovery_code;
            codeArea.hidden = false;
            report(codeStatus,'Recovery code generated. Any previous code no longer works.');
          }
          updateRecoveryState(recoveryState,data.expires_at);
        } else {
          report(codeStatus,'Recovery code revoked.');
          updateRecoveryState(recoveryState,null);
        }
      } catch (error) {
        report(codeStatus,error.message,true);
      } finally {
        password.value = '';
        generate.disabled = false;
        revoke.disabled = false;
      }
    }
    codeForm.onsubmit = event => { event.preventDefault(); manageCode('POST'); };
    revoke.onclick = () => { if (codeForm.reportValidity()) manageCode('DELETE'); };
    const page = host.closest('.view');
    if (page) new MutationObserver(() => {
      if (page.classList.contains('hidden')) {
        clearCode();
        password.value = '';
      }
    }).observe(page,{attributes:true,attributeFilter:['class']});
    codeForm.append(generate,revoke,codeStatus,codeArea);
    const security=el('details');security.append(el('summary','Password recovery'),
      el('h3','Offline password recovery'),
      el('p','Set up a private recovery code before you need it. Generating a new code replaces the old one. A password or login-email change invalidates it.'),
      recoveryState,codeForm);host.append(el('h3','Personal information'),profile,security);
    const invalidateDisplay = () => {
      credentialEpoch++;
      clearCode();
      password.value = '';
      report(codeStatus,'');
    };
    return {name,phone,recoveryState,profileStatus,invalidateDisplay};
  }
  function updateRecoveryState(node, expires) {
    node.textContent = expires
      ? 'A recovery code is active until ' + new Date(expires * 1000).toLocaleDateString() + '.'
      : 'No active offline recovery code.';
  }

  window.parkflowLoadAccountSettings = async () => {
    const generation = ++reloadGeneration;
    const host = document.getElementById('customerAccountSettings');
    if (!host) return;
    try {
      const data = await api('/api/account/settings');
      if (generation !== reloadGeneration) return;
      host.hidden = false;
      if (!settings) settings = mountSettings(host);
      settings.name.value = data.name || '';
      settings.phone.value = data.phone || '';
      updateRecoveryState(settings.recoveryState, data.recovery_code_expires_at);
    } catch (error) {
      if (generation !== reloadGeneration) return;
      if (error.message === 'Required role is not assigned') host.hidden = true;
      else if (settings) report(settings.profileStatus,error.message,true);
      else {
        const message = status();
        report(message,error.message,true);
        host.replaceChildren(message);
      }
    }
  };
  window.parkflowCredentialsUpdated = () => {
    settings?.invalidateDisplay();
    return window.parkflowLoadAccountSettings();
  };
  mountReset();
})();
