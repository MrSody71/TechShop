/* Дополнительная проверка форм. Сервер повторно проверяет все значения. */
'use strict';
function validateField(field) {
  field.setCustomValidity('');
  const value = field.value;
  // Проверяем имя после удаления краевых пробелов, как сервер.
  if (field.name === 'customer_name' &&
      (value.trim().length < 2 || /[\x00-\x1f]/.test(value.trim()))) {
    field.setCustomValidity('Введите имя: от 2 до 100 символов без управляющих знаков.');
  }
  if (field.name === 'name' && !value.trim()) {
    field.setCustomValidity('Введите название товара.');
  }
  // Число цифр телефона проверяется отдельно от разрешённых разделителей.
  if (field.name === 'phone') {
    const phone = value.trim();
    const digits = phone.replace(/\D/g, '');
    if (!/^\+?[0-9 ()-]{10,30}$/.test(phone) || digits.length < 10 || digits.length > 15) {
      field.setCustomValidity('Введите телефон из 10–15 цифр с допустимыми разделителями.');
    }
  }
  // HTML проверяет диапазон, а эта проверка запрещает экспоненциальную запись.
  if (field.type === 'number' && value && !/^[0-9]{1,10}$/.test(value)) {
    field.setCustomValidity('Введите целое число обычными цифрами.');
  }
  if (field.type === 'file' && field.files[0] && field.files[0].size > 2 * 1024 * 1024) {
    field.setCustomValidity('Размер изображения не должен превышать 2 МиБ.');
  }
}
// Без JavaScript остаются встроенные HTML-ограничения и серверная проверка.
document.querySelectorAll('form').forEach((form) => {
  const fields = form.querySelectorAll('input:not([type=hidden]), textarea, select');
  fields.forEach((field) => {
    field.addEventListener('input', () => validateField(field));
    field.addEventListener('change', () => validateField(field));
  });
  form.addEventListener('submit', (event) => {
    fields.forEach(validateField);
    if (!form.reportValidity()) event.preventDefault();
  });
});
