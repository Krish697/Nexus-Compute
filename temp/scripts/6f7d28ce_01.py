import pandas as pd
import seaborn as sns
import sklearn
insurance_data = pd.read_csv("insurance.csv")
insurance_data
X = insurance_data.drop(columns = ["charges","region"])
y = insurance_data["charges"]

X["sex"] = X["sex"].map({"female":1,"male":0})
X["smoker"] = X["smoker"].map({"yes":1,"no":0})
from sklearn.model_selection import train_test_split
X_train, X_test, y_train, y_test = train_test_split(X, y, test_size=0.33, random_state=42)
from sklearn.linear_model import LinearRegression
model = LinearRegression()
model.fit(X_train,y_train)
pred_values = model.predict(X_test)
print(pred_values)