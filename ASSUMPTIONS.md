# Assumptions made while building (change any of them in Settings or ask for a change)

1. The shop is **VAT-registered at 16 %**. Prices include VAT. Profit checks for points and promotions use prices without VAT, so some low-margin items (e.g. pads) earn no points.
2. **Spray by measure** is one product "Perfume spray by measure", KSh 25 per 25 ml. Its buying cost is not in the price list, so it earns no points until the cost is entered (receive a bottle in ml with its price).
3. Price-list rows with two buying prices ("180/200") use the **higher** one; two selling prices use the **first**. Pack prices with "*" are left without cost. All are flagged.
4. Workbook categories map to: Electronics, Oraimo, Toiletries, Hair, Beauty, Party, Home decor, Perfumes, Jewellery & accessories, Stationery (+ Spray by measure). Electronics, Oraimo and Stationery earn half points; spray earns double.
5. Opening stock is **0** for all imported items until the first stock take. Items never counted show "Not counted" and give no alerts.
6. One till ("POS1") per shop for now; more tills only need a different till name.
7. Customers sign in to `/my/` with their phone and a one-time SMS code.
8. Returns: 7 days, opened cosmetics/perfumes not returnable unless faulty (owner PIN).

# Open questions for the owner (Appendix E.6 – please decide)
1. Real shop name, address, KRA PIN, logo, owner phone.
2. M-Pesa: Till (Buy Goods) or Paybill, and the Daraja keys.
3. Which SMS provider and sender ID; which eTIMS integrator.
4. Is the shop VAT-registered? (If not, untick VAT – more items will earn points.)
5. Points values (KSh 10 per point, 1,000 to redeem) – keep or change?
6. B2G1 partial return refunds KSh 0 by the re-pricing rule – keep?
7. Shortfall of spent points taken from a money refund – keep?
8. Buying cost of the spray (per ml) and the missing costs flagged on 200+ items.
