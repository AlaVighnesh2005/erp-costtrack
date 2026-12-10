async function chooseProject(page, testid, number) {
  await page.getByTestId(testid).click();
  await page.getByTestId(`${testid}-search`).fill(number);
  await page.getByRole("dialog", { name: "Select project" }).getByRole("option").filter({ hasText: number }).click();
}

module.exports = { chooseProject };
